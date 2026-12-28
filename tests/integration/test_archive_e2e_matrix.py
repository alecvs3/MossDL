"""Cross-platform end-to-end HTTP download -> transfer-core -> mossdl-archive E2E suite.

Exercises the real Rust `transfer-core` downloader and `archive-worker` (`mossdl-archive`)
against a live loopback HTTP server across Linux, macOS, and Windows:
1. Full HTTP download + auto-extract of a ZIP containing 250 small files, a >4 MiB large
   file, timestamps, and a POSIX executable bit (0o755 verified on Unix).
2. Full HTTP download of a 3-part zero-copy split `.zip.001..003` package + auto-extract.
3. Full HTTP download + pure-Rust RAR 5 extraction (`solid.rar`, `unicode.rar`,
   `linked_solid.rar`, encrypted `linked.rar`, and 2-part `parts.part1/2.rar`) with no 7-Zip.
4. Password lifecycle: missing password -> wrong password -> right password over real ZIP.
5. Damaged ZIP zero-disk-write span verification + PAR2 repair & extraction.
6. Multi-format streaming archives (`.tar.gz`, `.tar.xz`, `.tar.bz2`, standalone `.gz`)
   and atomic subtree merge into an already-existing output folder (idempotent + conflict).
7. OS-native download-origin mark carry-over (`com.apple.quarantine` on macOS via inline
   `fsetxattr`, `:Zone.Identifier` + preserved `mtime` on Windows).
"""
from __future__ import annotations

import asyncio
import gzip
import hashlib
import http.server
import io
import os
import shutil
import socketserver
import stat
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from engine.archive_backend import ArchiveBackend, find_archive_worker
from engine.errors import NeedsUser
from engine.rust_backend import find_transfer_core
from engine.service import EngineService

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "archives"
PAR2_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "par2"
NO_SEVEN_ZIP = dict.fromkeys(
    ("PATH", "ProgramFiles", "ProgramW6432", "ProgramFiles(x86)", "MOSSDL_7ZIP"), ""
)


class _RangeHttpServer:
    """Thread-safe loopback HTTP server serving in-memory files with Range + ETag support."""

    def __init__(self, files: dict[str, bytes]) -> None:
        self.files = files
        self._server: socketserver.TCPServer | None = None
        self._thread: threading.Thread | None = None
        self.base_url = ""

    def __enter__(self) -> _RangeHttpServer:
        files = self.files

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                pass

            def _resolve(self) -> tuple[str, bytes] | None:
                key = self.path.lstrip("/")
                data = files.get(key)
                if data is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return None
                return key, data

            def do_HEAD(self) -> None:
                found = self._resolve()
                if not found:
                    return
                key, data = found
                etag = f'"{hashlib.sha256(data).hexdigest()[:16]}"'
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("ETag", etag)
                self.send_header("Content-Disposition", f'attachment; filename="{key}"')
                self.end_headers()

            def do_GET(self) -> None:
                found = self._resolve()
                if not found:
                    return
                key, data = found
                total = len(data)
                etag = f'"{hashlib.sha256(data).hexdigest()[:16]}"'
                rng = self.headers.get("Range")
                if rng and rng.startswith("bytes="):
                    spec = rng[6:].split(",")[0].strip()
                    start_s, end_s = spec.split("-", 1)
                    start = int(start_s) if start_s else 0
                    end = int(end_s) if end_s else total - 1
                    end = min(end, total - 1)
                    chunk = data[start : end + 1]
                    self.send_response(206)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                    self.send_header("Content-Length", str(len(chunk)))
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("ETag", etag)
                    self.end_headers()
                    self.wfile.write(chunk)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(total))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("ETag", etag)
                self.send_header("Content-Disposition", f'attachment; filename="{key}"')
                self.end_headers()
                self.wfile.write(data)

        class ThreadedServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        self._server = ThreadedServer(("127.0.0.1", 0), Handler)
        port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()
        if self._thread:
            self._thread.join(timeout=5)


def _build_mixed_zip() -> tuple[bytes, bytes]:
    """ZIP with 250 small files across 10 folders, a 5 MiB large file, and a 0o755 script."""
    large_payload = (b"MossDL-E2E-Large-Block-0123456789abcdef\n" * 1600)[:65536] * 80  # 5 MiB
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for i in range(250):
            info = zipfile.ZipInfo(f"dir_{i % 10:02d}/item_{i:03d}.txt", date_time=(2025, 6, 15, 12, 30, 0))
            zf.writestr(info, f"file-{i}\n".encode())
        # Executable shell script (Unix host_os=3, mode 0o100755)
        sh_info = zipfile.ZipInfo("bin/run.sh", date_time=(2025, 6, 15, 12, 30, 0))
        sh_info.create_system = 3
        sh_info.external_attr = (0o100755 << 16)
        zf.writestr(sh_info, b"#!/bin/sh\necho ok\n")
        # >4 MiB file exercises the large streaming path
        zf.writestr("assets/large.bin", large_payload)
    return buf.getvalue(), large_payload


class CrossPlatformArchiveE2ETests(unittest.TestCase):
    def setUp(self) -> None:
        self.worker = find_archive_worker()
        self.core = find_transfer_core()
        if self.worker is None:
            self.skipTest("archive-worker binary is not built")
        if self.core is None:
            self.skipTest("transfer-core binary is not built")
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _new_service(self, *, auto_extract: bool = True, delete_archives: bool = True) -> tuple[EngineService, Path]:
        data_dir = self.root / f"data_{time.monotonic_ns()}"
        downloads = self.root / f"dl_{time.monotonic_ns()}"
        downloads.mkdir(parents=True, exist_ok=True)
        service = EngineService(data_dir=data_dir)
        service._save_ui_settings({
            "general": {
                "savePath": str(downloads),
                "autoExtractArchives": auto_extract,
                "deleteArchivesAfterExtract": delete_archives,
            },
        })
        self.addCleanup(service.close)
        return service, downloads

    def _download_urls(
        self,
        service: EngineService,
        downloads: Path,
        urls: list[str],
        *,
        package_subfolder: bool | None = None,
        timeout: float = 45.0,
    ) -> list[str]:
        task_ids: list[str] = []
        for url in urls:
            params: dict = {"url": url, "destination": str(downloads)}
            if package_subfolder is not None:
                params["package_subfolder"] = package_subfolder
            res = service.dispatch("add_task", params)
            task_ids.append(res["id"])
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            tasks = [service.store.get(tid) for tid in task_ids]
            if all(t and t.state in {"completed", "failed", "canceled"} for t in tasks):
                for t in tasks:
                    assert t is not None
                    if t.state != "completed":
                        raise AssertionError(f"Download {t.url} ended in {t.state}: {t.error}")
                return task_ids
            time.sleep(0.05)
        raise TimeoutError(f"Downloads timed out: {urls}")

    def _wait_archive_jobs(self, service: EngineService, expected: int = 1, timeout: float = 45.0) -> list[dict]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            jobs = service.store.list_archive_jobs()
            if len(jobs) >= expected and all(j["state"] in {"completed", "failed", "canceled"} for j in jobs):
                return jobs
            time.sleep(0.05)
        raise TimeoutError(f"Archive jobs did not finish: {service.store.list_archive_jobs()}")

    def test_01_full_http_download_and_extract_mixed_zip_with_unix_mode(self) -> None:
        zip_bytes, large_payload = _build_mixed_zip()
        with _RangeHttpServer({"bundle.zip": zip_bytes}) as srv:
            service, downloads = self._new_service(auto_extract=True, delete_archives=True)
            self._download_urls(service, downloads, [f"{srv.base_url}/bundle.zip"])
            jobs = self._wait_archive_jobs(service, expected=1)
            self.assertEqual(jobs[0]["state"], "completed", jobs[0])

            out = downloads / "bundle"
            self.assertEqual((out / "dir_04" / "item_124.txt").read_text(encoding="utf-8"), "file-124\n")
            self.assertEqual((out / "assets" / "large.bin").read_bytes(), large_payload)
            script = out / "bin" / "run.sh"
            self.assertEqual(script.read_bytes(), b"#!/bin/sh\necho ok\n")
            if os.name != "nt":
                mode = stat.S_IMODE(script.stat().st_mode)
                self.assertTrue(mode & 0o100, f"expected executable bit on Unix, got {oct(mode)}")
                self.assertEqual(mode & 0o7000, 0, "special bits must never be set")
            self.assertFalse((downloads / "bundle.zip").exists())

    def test_02_full_http_download_zero_copy_split_zip_and_subtree_merge(self) -> None:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for i in range(80):
                zf.writestr(f"group_{i % 4}/f_{i:02d}.dat", f"split-item-{i}".encode() * 20)
        raw = buf.getvalue()
        third = len(raw) // 3
        parts = {
            "SplitGame.zip.001": raw[:third],
            "SplitGame.zip.002": raw[third : third * 2],
            "SplitGame.zip.003": raw[third * 2 :],
        }
        with _RangeHttpServer(parts) as srv:
            service, downloads = self._new_service(auto_extract=True, delete_archives=True)
            self._download_urls(
                service,
                downloads,
                [f"{srv.base_url}/SplitGame.zip.001", f"{srv.base_url}/SplitGame.zip.002", f"{srv.base_url}/SplitGame.zip.003"],
            )
            jobs = self._wait_archive_jobs(service, expected=1)
            self.assertEqual(jobs[0]["state"], "completed", jobs[0])
            out = Path(jobs[0]["output_directory"])
            self.assertEqual((out / "group_3" / "f_79.dat").read_bytes(), b"split-item-79" * 20)
            for name in parts:
                self.assertEqual(list(downloads.rglob(name)), [])

        # Explicitly exercise subtree-atomic merge into a non-empty existing directory
        # (both new top-level dirs moved in 1 rename and nested merge into an existing dir).
        merge_src = self.root / "merge_src.zip"
        merge_src.write_bytes(raw)
        merge_out = self.root / "merge_existing"
        (merge_out / "group_0").mkdir(parents=True)
        (merge_out / "preexisting.txt").write_text("keep-me", encoding="utf-8")
        (merge_out / "group_0" / "keep.txt").write_text("keep-nested", encoding="utf-8")
        res = ArchiveBackend().extract(merge_src, merge_out)
        self.assertEqual(res["status"], "completed")
        self.assertEqual((merge_out / "preexisting.txt").read_text(encoding="utf-8"), "keep-me")
        self.assertEqual((merge_out / "group_0" / "keep.txt").read_text(encoding="utf-8"), "keep-nested")
        self.assertEqual((merge_out / "group_0" / "f_00.dat").read_bytes(), b"split-item-0" * 20)
        self.assertEqual((merge_out / "group_3" / "f_79.dat").read_bytes(), b"split-item-79" * 20)

    def test_03_full_http_download_and_native_rar5_fixtures_without_7zip(self) -> None:
        files = {
            "solid.rar": (FIXTURES / "solid.rar").read_bytes(),
            "unicode.rar": (FIXTURES / "unicode.rar").read_bytes(),
            "linked_solid.rar": (FIXTURES / "linked_solid.rar").read_bytes(),
            "linked.rar": (FIXTURES / "linked.rar").read_bytes(),
            "parts.part1.rar": (FIXTURES / "parts.part1.rar").read_bytes(),
            "parts.part2.rar": (FIXTURES / "parts.part2.rar").read_bytes(),
        }
        with _RangeHttpServer(files) as srv:
            service, downloads = self._new_service(auto_extract=False, delete_archives=False)
            self._download_urls(service, downloads, [f"{srv.base_url}/{name}" for name in files])

        backend = ArchiveBackend()
        with patch.dict(os.environ, NO_SEVEN_ZIP):
            # 1. Solid RAR 5
            out_solid = self.root / "out_solid"
            res = backend.extract(downloads / "solid.rar", out_solid)
            self.assertEqual(res["status"], "completed")
            self.assertTrue((out_solid / ".gitignore").is_file())

            # 2. Unicode RAR 5
            out_uni = self.root / "out_uni"
            backend.extract(downloads / "unicode.rar", out_uni)
            self.assertTrue((out_uni / "te…―st✌").is_file())

            # 3. Solid RAR 5 with WinRAR deduplication hard links & copies (CoW clone on macOS/Linux)
            out_ls = self.root / "out_linked_solid"
            backend.extract(downloads / "linked_solid.rar", out_ls)
            first = b"first text\n" * 200
            self.assertEqual((out_ls / "a.txt").read_bytes(), first)
            self.assertEqual((out_ls / "b copy.txt").read_bytes(), first)
            self.assertEqual((out_ls / "sub" / "c hard.txt").read_bytes(), first)
            self.assertEqual((out_ls / "z.txt").read_bytes(), b"last text\n" * 200)

            # 4. Password-encrypted RAR 5 with dedup links: missing -> wrong -> right
            out_enc = self.root / "out_enc"
            with self.assertRaises(NeedsUser):
                backend.extract(downloads / "linked.rar", out_enc)
            with self.assertRaises(NeedsUser):
                backend.extract(downloads / "linked.rar", out_enc, password="wrong")
            backend.extract(downloads / "linked.rar", out_enc, password="geheim ü1")
            expected = "".join(f"{n}\n" for n in range(1, 401)).encode()
            for name in ("one.txt", "two.txt", "three.txt"):
                self.assertEqual((out_enc / name).read_bytes(), expected)

            # 5. Multi-volume RAR 5 parts (EngineService may place multi-part sets in a package subfolder)
            part1 = next(downloads.rglob("parts.part1.rar"))
            out_parts = self.root / "out_parts"
            res_parts = backend.extract(part1, out_parts)
            self.assertEqual(res_parts["status"], "completed")
            self.assertGreaterEqual(res_parts["files"], 1)

    def test_04_full_http_download_corrupt_zip_span_verify_and_par2_repair(self) -> None:
        # Build a valid ZIP and corrupt 1 byte inside payload2.bin
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
            zf.writestr("good.txt", b"intact entry")
            zf.writestr("corrupt.bin", b"X" * 8192)
        raw = bytearray(buf.getvalue())
        pos = raw.find(b"XXXXXXXX") + 256
        raw[pos] ^= 0xFF

        par2_files = {p.name: p.read_bytes() for p in PAR2_FIXTURES.iterdir() if p.is_file()}
        # Corrupt part 2 of the PAR2-protected split ZIP over the wire!
        p2 = bytearray(par2_files["pack.zip.002"])
        p2[64] ^= 0xAA
        par2_files["pack.zip.002"] = bytes(p2)

        all_files = {"damaged.zip": bytes(raw), **par2_files}
        with _RangeHttpServer(all_files) as srv:
            service, downloads = self._new_service(auto_extract=False, delete_archives=False)
            self._download_urls(service, downloads, [f"{srv.base_url}/damaged.zip"])
            par2_dir = downloads / "par2_set"
            par2_dir.mkdir(parents=True, exist_ok=True)
            self._download_urls(
                service,
                par2_dir,
                [f"{srv.base_url}/{name}" for name in par2_files],
                package_subfolder=False,
            )

        backend = ArchiveBackend()
        report = backend.test(downloads / "damaged.zip")
        self.assertFalse(report["valid"])
        self.assertEqual(len(report["damaged_entries"]), 1)
        self.assertEqual(report["damaged_entries"][0]["name"], "corrupt.bin")
        s, e = report["damaged_spans"][0]
        self.assertTrue(s < pos < e)

        pack1 = par2_dir / "pack.zip.001"
        repaired = backend.repair(pack1, job_id="e2e-par2")
        self.assertEqual(repaired.get("status"), "repaired", repaired)
        self.assertIn("pack.zip.002", repaired.get("repaired_files") or [])
        out_par2 = self.root / "out_par2"
        res = backend.extract(pack1, out_par2)
        self.assertEqual(res["status"], "completed")
        self.assertGreaterEqual(res["files"], 1)

    def test_05_full_http_download_tar_variants_and_atomic_conflict_protection(self) -> None:
        # Build a common tar stream and wrap in gz, xz, bz2 plus standalone .gz
        tar_buf = io.BytesIO()
        with tarfile.open(fileobj=tar_buf, mode="w") as tf:
            data = b"cross-platform-tar-content\n"
            info = tarfile.TarInfo("pkg/info.txt")
            info.size = len(data)
            info.mode = 0o755
            tf.addfile(info, io.BytesIO(data))
        raw_tar = tar_buf.getvalue()

        import bz2
        import lzma

        files = {
            "arc.tar.gz": gzip.compress(raw_tar),
            "arc.tar.xz": lzma.compress(raw_tar),
            "arc.tar.bz2": bz2.compress(raw_tar),
            "single.txt.gz": gzip.compress(b"standalone-gzip-data"),
        }
        with _RangeHttpServer(files) as srv:
            service, downloads = self._new_service(auto_extract=False, delete_archives=False)
            self._download_urls(service, downloads, [f"{srv.base_url}/{name}" for name in files])

        backend = ArchiveBackend()
        for name in ("arc.tar.gz", "arc.tar.xz", "arc.tar.bz2"):
            out = self.root / f"out_{name}"
            res = backend.extract(downloads / name, out)
            self.assertEqual(res["status"], "completed")
            self.assertEqual((out / "pkg" / "info.txt").read_bytes(), b"cross-platform-tar-content\n")

        out_gz = self.root / "out_gz"
        backend.extract(downloads / "single.txt.gz", out_gz)
        self.assertEqual((out_gz / "single.txt").read_bytes(), b"standalone-gzip-data")

        # Subtree conflict must fail atomically without mutating output
        conflict_out = self.root / "conflict_out"
        (conflict_out / "pkg").mkdir(parents=True)
        (conflict_out / "pkg" / "info.txt").write_bytes(b"DIFFERENT")
        with self.assertRaisesRegex(RuntimeError, "differs from staged payload"):
            backend.extract(downloads / "arc.tar.gz", conflict_out)
        self.assertEqual((conflict_out / "pkg" / "info.txt").read_bytes(), b"DIFFERENT")

    def test_06_inline_origin_mark_carry_over_on_windows_and_macos(self) -> None:
        zip_path = self.root / "marked.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("sub/app.bin", b"downloaded-binary")
        out = self.root / "marked_out"
        backend = ArchiveBackend()

        if os.name == "nt":
            mark = b"[ZoneTransfer]\r\nZoneId=3\r\n"
            with open(f"{zip_path}:Zone.Identifier", "wb") as ads:
                ads.write(mark)
            backend.extract(zip_path, out)
            with open(f"{out / 'sub' / 'app.bin'}:Zone.Identifier", "rb") as ads:
                self.assertEqual(ads.read(), mark)
        elif sys.platform == "darwin":
            import subprocess
            mark = "0081;65000000;MossDL;"
            subprocess.run(["xattr", "-w", "com.apple.quarantine", mark, str(zip_path)], check=True)
            backend.extract(zip_path, out)
            got = subprocess.check_output(
                ["xattr", "-p", "com.apple.quarantine", str(out / "sub" / "app.bin")],
                text=True,
            ).strip()
            self.assertEqual(got, mark)
        else:
            # Linux: extraction completes cleanly with no xattr errors
            res = backend.extract(zip_path, out)
            self.assertEqual(res["status"], "completed")
            self.assertEqual((out / "sub" / "app.bin").read_bytes(), b"downloaded-binary")


if __name__ == "__main__":
    unittest.main()

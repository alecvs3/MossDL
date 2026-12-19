from __future__ import annotations

import asyncio
import gzip
import io
import tarfile
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock

from engine.archive_backend import ArchiveBackend, find_archive_worker
from engine.archive_joiner import ArchiveOrchestrator, MultiPartDetector
from engine.models import DownloadTask, ResolvedItem
from engine.service import EngineService


class ArchiveWorkerUpgradesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_path = Path(self._tmp.name)

    def test_detect_single_archive_supports_new_compressed_formats(self) -> None:
        cases = [
            ("bundle.tar.xz", ("bundle", "tar.xz")),
            ("bundle.txz", ("bundle", "tar.xz")),
            ("bundle.tar.bz2", ("bundle", "tar.bz2")),
            ("bundle.tbz2", ("bundle", "tar.bz2")),
            ("bundle.tar.zst", ("bundle", "tar.zst")),
            ("bundle.tzst", ("bundle", "tar.zst")),
            ("blob.xz", ("blob", "xz")),
            ("blob.bz2", ("blob", "bz2")),
            ("blob.zst", ("blob", "zst")),
        ]
        for name, expected in cases:
            self.assertEqual(MultiPartDetector.detect_single_archive(name), expected)

    def test_is_zero_copy_split_archive_classification(self) -> None:
        self.assertTrue(MultiPartDetector.is_zero_copy_split_archive("archive.7z"))
        self.assertTrue(MultiPartDetector.is_zero_copy_split_archive("archive.zip"))
        self.assertTrue(MultiPartDetector.is_zero_copy_split_archive("archive.tar.zst"))
        self.assertTrue(MultiPartDetector.is_zero_copy_split_archive("archive.tar.xz"))
        self.assertFalse(MultiPartDetector.is_zero_copy_split_archive("movie.mkv"))
        self.assertFalse(MultiPartDetector.is_zero_copy_split_archive("disk.iso"))
        self.assertFalse(MultiPartDetector.is_zero_copy_split_archive("legacy.rar"))

    def test_process_package_uses_zero_copy_for_split_zip(self) -> None:
        p1 = self.tmp_path / "pack.zip.001"
        p2 = self.tmp_path / "pack.zip.002"
        p1.write_bytes(b"PK\x03\x04part1")
        p2.write_bytes(b"part2")

        backend = MagicMock(spec=ArchiveBackend)
        backend.available.return_value = True
        backend.extract.return_value = {"status": "completed", "files": 1, "bytes": 10}

        out_dir = self.tmp_path / "out"
        orchestrator = ArchiveOrchestrator(archive_backend=backend)
        res = orchestrator.process_package(self.tmp_path, "pack.zip", "split_binary", output_directory=out_dir)

        self.assertTrue(res["success"])
        self.assertEqual(res["action"], "extracted_multivolume")
        self.assertFalse((self.tmp_path / "pack.zip").exists())
        backend.extract.assert_called_once_with(str(p1.resolve()), str(out_dir.resolve()), None, password=None)

    def test_archive_backend_resolves_password_ref_without_mutating_callers(self) -> None:
        resolver = MagicMock(return_value="s3cr3t")
        backend = ArchiveBackend(password_resolver=resolver)
        params = backend._params(self.tmp_path / "a.zip", password_ref="secret:task-1")
        self.assertEqual(params["password"], "s3cr3t")
        self.assertEqual(params["password_ref"], "secret:task-1")
        resolver.assert_called_once_with("secret:task-1")

    @unittest.skipIf(find_archive_worker() is None, "archive-worker binary not built")
    def test_archive_worker_live_zero_copy_split_and_new_formats(self) -> None:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("hello.txt", "zero-copy split payload")
        raw = buf.getvalue()
        mid = len(raw) // 2
        (self.tmp_path / "demo.zip.001").write_bytes(raw[:mid])
        (self.tmp_path / "demo.zip.002").write_bytes(raw[mid:])

        out_dir = self.tmp_path / "extracted"
        orch = ArchiveOrchestrator()
        res = orch.process_package(self.tmp_path, "demo.zip", "split_binary", output_directory=out_dir)
        self.assertTrue(res["success"])
        self.assertFalse((self.tmp_path / "demo.zip").exists())
        self.assertEqual((out_dir / "hello.txt").read_text(encoding="utf-8"), "zero-copy split payload")

        txz_path = self.tmp_path / "sample.tar.xz"
        with tarfile.open(txz_path, "w:xz") as tf:
            payload = b"xz tar payload"
            info = tarfile.TarInfo(name="nested/data.txt")
            info.size = len(payload)
            tf.addfile(info, io.BytesIO(payload))

        out_xz = self.tmp_path / "out_xz"
        backend = ArchiveBackend()
        ext = backend.extract(txz_path, out_xz)
        self.assertEqual(ext["status"], "completed")
        self.assertEqual((out_xz / "nested" / "data.txt").read_bytes(), b"xz tar payload")

        mgz = self.tmp_path / "concat.txt.gz"
        mgz.write_bytes(gzip.compress(b"first+") + gzip.compress(b"second"))
        out_gz = self.tmp_path / "out_gz"
        backend.extract(mgz, out_gz)
        self.assertEqual((out_gz / "concat.txt").read_bytes(), b"first+second")

    @unittest.skipIf(find_archive_worker() is None, "archive-worker binary not built")
    def test_engine_service_zero_copy_001_splits_live_progress_and_cleanup(self) -> None:
        downloads = self.tmp_path / "downloads"
        downloads.mkdir()
        service = EngineService(self.tmp_path)
        try:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("bin/app.dat", b"Z" * 131072)
                zf.writestr("readme.txt", b"hello split zip")
            raw_zip = buf.getvalue()
            mid = len(raw_zip) // 2
            z1 = downloads / "GamePack.zip.001"
            z2 = downloads / "GamePack.zip.002"
            z1.write_bytes(raw_zip[:mid])
            z2.write_bytes(raw_zip[mid:])

            t1 = DownloadTask(
                "https://example.invalid/GamePack.zip.001", str(downloads),
                id="zip-p1", display_name="GamePack.zip.001", state="completed", stage="completed",
                package_key="pkg:gamepack", package_leader_id="zip-p1", integrity_state="size_verified",
                resolved=[ResolvedItem(provider="generic", source_url="https://example.invalid/GamePack.zip.001",
                                       display_name="GamePack.zip.001", relative_path="GamePack.zip.001", size=len(raw_zip[:mid]))],
            )
            t2 = DownloadTask(
                "https://example.invalid/GamePack.zip.002", str(downloads),
                id="zip-p2", display_name="GamePack.zip.002", state="completed", stage="completed",
                package_key="pkg:gamepack", package_leader_id="zip-p1", integrity_state="size_verified",
                resolved=[ResolvedItem(provider="generic", source_url="https://example.invalid/GamePack.zip.002",
                                       display_name="GamePack.zip.002", relative_path="GamePack.zip.002", size=len(raw_zip[mid:]))],
            )
            service.store.save(t1)
            service.store.save(t2)

            progress_events: list[dict] = []
            orig_emit = service.events.emit

            def _capture_emit(event_type, task_id, payload, dedupe_key=None):
                if event_type == "ArchiveProgress" and isinstance(payload, dict):
                    progress_events.append(dict(payload))
                return orig_emit(event_type, task_id, payload, dedupe_key)

            service.events.emit = _capture_emit  # type: ignore[method-assign]
            asyncio.run(service._on_download_completed(t2))

            jobs = service.store.list_archive_jobs()
            self.assertEqual(len(jobs), 1)
            job = jobs[0]
            self.assertEqual(job["operation"], "extract")
            self.assertEqual(Path(job["output_directory"]).name, "GamePack")

            deadline = time.monotonic() + 10.0
            cur = service.store.get_archive_job(job["id"])
            while cur and cur.state not in {"completed", "failed", "canceled"} and time.monotonic() < deadline:
                time.sleep(0.05)
                cur = service.store.get_archive_job(job["id"])
            self.assertIsNotNone(cur)
            self.assertEqual(cur.state, "completed", f"job failed: {cur and cur.error}")
            self.assertEqual((downloads / "GamePack" / "readme.txt").read_bytes(), b"hello split zip")
            self.assertEqual((downloads / "GamePack" / "bin" / "app.dat").read_bytes(), b"Z" * 131072)
            self.assertFalse(z1.exists())
            self.assertFalse(z2.exists())
            self.assertTrue(any("extracted_bytes" in e and "total_bytes" in e and "speed_bps" in e for e in progress_events))

            tbuf = io.BytesIO()
            with tarfile.open(fileobj=tbuf, mode="w:gz") as tf:
                payload = b"tar gz split payload"
                ti = tarfile.TarInfo("sub/hello.txt")
                ti.size = len(payload)
                tf.addfile(ti, io.BytesIO(payload))
            raw_tgz = tbuf.getvalue()
            mid_t = len(raw_tgz) // 2
            tg1 = downloads / "TarPack.tar.gz.001"
            tg2 = downloads / "TarPack.tar.gz.002"
            tg1.write_bytes(raw_tgz[:mid_t])
            tg2.write_bytes(raw_tgz[mid_t:])
            tt1 = DownloadTask(
                "https://example.invalid/TarPack.tar.gz.001", str(downloads),
                id="tgz-p1", display_name="TarPack.tar.gz.001", state="completed", stage="completed",
                package_key="pkg:tarpack", package_leader_id="tgz-p1", integrity_state="size_verified",
                resolved=[ResolvedItem(provider="generic", source_url="https://example.invalid/TarPack.tar.gz.001",
                                       display_name="TarPack.tar.gz.001", relative_path="TarPack.tar.gz.001", size=len(raw_tgz[:mid_t]))],
            )
            tt2 = DownloadTask(
                "https://example.invalid/TarPack.tar.gz.002", str(downloads),
                id="tgz-p2", display_name="TarPack.tar.gz.002", state="completed", stage="completed",
                package_key="pkg:tarpack", package_leader_id="tgz-p1", integrity_state="size_verified",
                resolved=[ResolvedItem(provider="generic", source_url="https://example.invalid/TarPack.tar.gz.002",
                                       display_name="TarPack.tar.gz.002", relative_path="TarPack.tar.gz.002", size=len(raw_tgz[mid_t:]))],
            )
            service.store.save(tt1)
            service.store.save(tt2)
            asyncio.run(service._on_download_completed(tt2))
            tgz_job = next(j for j in service.store.list_archive_jobs() if j["package_key"] == "pkg:tarpack")
            self.assertEqual(tgz_job["operation"], "extract")
            self.assertEqual(Path(tgz_job["output_directory"]).name, "TarPack")
            deadline = time.monotonic() + 10.0
            cur2 = service.store.get_archive_job(tgz_job["id"])
            while cur2 and cur2.state not in {"completed", "failed", "canceled"} and time.monotonic() < deadline:
                time.sleep(0.05)
                cur2 = service.store.get_archive_job(tgz_job["id"])
            self.assertIsNotNone(cur2)
            self.assertEqual(cur2.state, "completed", f"tgz job failed: {cur2 and cur2.error}")
            self.assertEqual((downloads / "TarPack" / "sub" / "hello.txt").read_bytes(), b"tar gz split payload")
            self.assertFalse(tg1.exists())
            self.assertFalse(tg2.exists())

            iso1 = downloads / "Disc.iso.001"
            iso2 = downloads / "Disc.iso.002"
            iso1.write_bytes(b"ISO-PART-1")
            iso2.write_bytes(b"ISO-PART-2")
            ti2 = DownloadTask(
                "https://example.invalid/Disc.iso.002", str(downloads),
                id="iso-p2", display_name="Disc.iso.002", state="completed", stage="completed",
                package_key="pkg:disc", package_leader_id="iso-p2", integrity_state="size_verified",
                resolved=[ResolvedItem(provider="generic", source_url="https://example.invalid/Disc.iso.002",
                                       display_name="Disc.iso.002", relative_path="Disc.iso.002", size=10)],
            )
            service.store.save(ti2)
            asyncio.run(service._on_download_completed(ti2))
            iso_job = next(j for j in service.store.list_archive_jobs() if j["package_key"] == "pkg:disc")
            self.assertEqual(iso_job["operation"], "join_verify")
            deadline = time.monotonic() + 10.0
            cur3 = service.store.get_archive_job(iso_job["id"])
            while cur3 and cur3.state not in {"completed", "failed", "canceled"} and time.monotonic() < deadline:
                time.sleep(0.05)
                cur3 = service.store.get_archive_job(iso_job["id"])
            self.assertIsNotNone(cur3)
            self.assertEqual(cur3.state, "completed", f"iso job failed: {cur3 and cur3.error}")
            self.assertEqual((downloads / "Disc.iso").read_bytes(), b"ISO-PART-1ISO-PART-2")
        finally:
            service.close()


if __name__ == "__main__":
    unittest.main()

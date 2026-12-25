"""Unit tests for engine.node_driver_manager (system Node reuse + slim on-demand fetch)."""

from __future__ import annotations

import hashlib
import http.server
import io
import os
import re
import socketserver
import sys
import tarfile
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from engine import node_driver_manager as ndm


class _RangeDistServer(http.server.BaseHTTPRequestHandler):
    files: dict[str, bytes] = {}

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:  # noqa: N802
        name = self.path.lstrip("/")
        data = self.files.get(name)
        if data is None:
            self.send_error(404)
            return
        rng = self.headers.get("Range")
        if rng:
            m = re.match(r"bytes=(\d+)-(\d*)", rng)
            if m:
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else len(data) - 1
                end = min(end, len(data) - 1)
                chunk = data[start : end + 1]
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
                self.send_header("Content-Length", str(len(chunk)))
                self.end_headers()
                self.wfile.write(chunk)
                return
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class NodeDriverManagerTests(unittest.TestCase):
    def test_parse_node_version_accepts_and_rejects_versions(self) -> None:
        self.assertEqual(ndm.parse_node_version("v22.14.0"), (22, 14, 0))
        self.assertEqual(ndm.parse_node_version("20.11.1\n"), (20, 11, 1))
        self.assertIsNone(ndm.parse_node_version("not-a-version"))

    def test_find_compatible_node_reuses_system_when_ge_20(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_sys = Path(tmp) / ("node.exe" if sys.platform == "win32" else "node")
            fake_sys.write_bytes(b"fake")
            with mock.patch.dict(os.environ, {"PLAYWRIGHT_NODEJS_PATH": ""}), \
                 mock.patch.object(ndm, "_bundled_driver_node", return_value=None), \
                 mock.patch.object(ndm, "DEFAULT_NODE_DIR", Path(tmp) / "empty"), \
                 mock.patch.object(ndm.shutil, "which", return_value=str(fake_sys)), \
                 mock.patch.object(ndm, "probe_node_version", return_value="v22.14.0"):
                path, ver, src = ndm.find_compatible_node(allow_system=True)
                self.assertEqual(path, fake_sys)
                self.assertEqual(ver, "v22.14.0")
                self.assertEqual(src, "system")

    def test_ensure_node_driver_range_zip_extracts_only_node_binary(self) -> None:
        self._install_from_zip(good=True)

    def test_a_changed_node_binary_is_refused_and_removed(self) -> None:
        self._install_from_zip(good=False)

    def _install_from_zip(self, good: bool) -> None:
        zip_buf = io.BytesIO()
        with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("node-v22.14.0-win-x64/node.exe", b"NODE_BINARY_BYTES" * 1024)
            zf.writestr("node-v22.14.0-win-x64/node_modules/npm/big.js", b"NPM_SKIPPED" * 4096)
        zip_bytes = zip_buf.getvalue()
        sha = hashlib.sha256(zip_bytes).hexdigest()
        node_sha = hashlib.sha256(b"NODE_BINARY_BYTES" * 1024).hexdigest() if good else "0" * 64
        shasums = f"{sha}  node-v22.14.0-win-x64.zip\n{node_sha}  win-x64/node.exe\n".encode("utf-8")

        handler_cls = type("DistHandler", (_RangeDistServer,), {
            "files": {
                "node-v22.14.0-win-x64.zip": zip_bytes,
                "SHASUMS256.txt": shasums,
            }
        })
        httpd = socketserver.TCPServer(("127.0.0.1", 0), handler_cls)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                managed_dir = Path(tmp) / "node"
                seen: list[tuple[int, str]] = []
                with mock.patch.dict(os.environ, {"PLAYWRIGHT_NODEJS_PATH": ""}), \
                     mock.patch.object(ndm, "DEFAULT_NODE_DIR", managed_dir), \
                     mock.patch.object(ndm, "_bundled_driver_node", return_value=None), \
                     mock.patch.object(ndm, "_platform_archive_name", return_value=("node-v22.14.0-win-x64.zip", "/node.exe")), \
                     mock.patch.object(ndm, "_node_bin_name", return_value="node.exe"), \
                     mock.patch.object(ndm, "probe_node_version", side_effect=lambda p: "v22.14.0" if p.is_file() else None):
                    if not good:
                        with self.assertRaisesRegex(RuntimeError, "SHA-256 mismatch"):
                            ndm.ensure_node_driver(allow_system=False, base_url=f"http://127.0.0.1:{port}")
                        self.assertFalse((managed_dir / "node.exe").exists())
                        return
                    status = ndm.ensure_node_driver(
                        progress_callback=lambda pct, msg: seen.append((pct, msg)),
                        allow_system=False,
                        base_url=f"http://127.0.0.1:{port}",
                    )
                    self.assertTrue(status["installed"])
                    self.assertEqual(status["version"], "v22.14.0")
                    self.assertTrue((managed_dir / "node.exe").is_file())
                    self.assertFalse((managed_dir / "node_modules").exists())
                    self.assertTrue(seen and seen[-1][0] == 100)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_ensure_node_driver_tar_xz_verifies_sha256_and_extracts_bin(self) -> None:
        tar_buf = io.BytesIO()
        payload = b"#!/bin/sh\necho v22.14.0\n"
        with tarfile.open(fileobj=tar_buf, mode="w:xz") as tf:
            info = tarfile.TarInfo("node-v22.14.0-linux-x64/bin/node")
            info.size = len(payload)
            info.mode = 0o755
            tf.addfile(info, io.BytesIO(payload))
        tar_bytes = tar_buf.getvalue()
        sha = hashlib.sha256(tar_bytes).hexdigest()
        shasums = f"{sha}  node-v22.14.0-linux-x64.tar.xz\n".encode("utf-8")

        handler_cls = type("TarHandler", (_RangeDistServer,), {
            "files": {
                "node-v22.14.0-linux-x64.tar.xz": tar_bytes,
                "SHASUMS256.txt": shasums,
            }
        })
        httpd = socketserver.TCPServer(("127.0.0.1", 0), handler_cls)
        port = httpd.server_address[1]
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                managed_dir = Path(tmp) / "node"
                with mock.patch.dict(os.environ, {"PLAYWRIGHT_NODEJS_PATH": ""}), \
                     mock.patch.object(ndm, "DEFAULT_NODE_DIR", managed_dir), \
                     mock.patch.object(ndm, "_bundled_driver_node", return_value=None), \
                     mock.patch.object(ndm, "_platform_archive_name", return_value=("node-v22.14.0-linux-x64.tar.xz", "/bin/node")), \
                     mock.patch.object(ndm, "_node_bin_name", return_value="node"), \
                     mock.patch.object(ndm, "probe_node_version", side_effect=lambda p: "v22.14.0" if p.is_file() else None):
                    status = ndm.ensure_node_driver(
                        allow_system=False,
                        base_url=f"http://127.0.0.1:{port}",
                    )
                    self.assertTrue(status["installed"])
                    self.assertEqual((managed_dir / "node").read_bytes(), payload)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_fresh_sandbox_isolates_prereqs_and_restores_env_on_exit(self) -> None:
        from engine import camoufox_manager, clearcote_manager

        with mock.patch.dict(os.environ, {"PLAYWRIGHT_NODEJS_PATH": "/fake/existing/node"}):
            res = ndm.enter_fresh_sandbox()
            sandbox_root = Path(res["sandbox_dir"])
            try:
                self.assertTrue(res["active"])
                self.assertTrue(sandbox_root.is_dir())
                self.assertTrue(ndm.is_fresh_sandbox_active())
                self.assertEqual(ndm.get_managed_node_dir(), sandbox_root / "node")
                self.assertEqual(clearcote_manager.get_clearcote_dir(), sandbox_root / "clearcote")
                self.assertEqual(camoufox_manager.get_camoufox_dir(), sandbox_root / "camoufox")
                # Even if host tools exist, sandbox pretends nothing is installed.
                self.assertEqual(ndm.find_compatible_node(allow_system=True), (None, None, "missing"))
                self.assertIsNone(clearcote_manager.get_clearcote_executable())
                self.assertIsNone(camoufox_manager.get_camoufox_executable())

                # Create dummy downloaded files and verify purge_sandbox_files deletes them immediately.
                for sub in ("node", "clearcote", "camoufox"):
                    d = sandbox_root / sub
                    d.mkdir(parents=True, exist_ok=True)
                    (d / "payload.bin").write_bytes(b"temp")
                purged = ndm.purge_sandbox_files()
                self.assertTrue(purged["cleaned"])
                self.assertEqual(set(purged["removed"]), {"node", "clearcote", "camoufox"})
                for sub in ("node", "clearcote", "camoufox"):
                    self.assertFalse((sandbox_root / sub).exists())
            finally:
                exit_res = ndm.exit_fresh_sandbox()

            self.assertFalse(exit_res["active"])
            self.assertFalse(sandbox_root.exists())
            self.assertEqual(os.environ.get("PLAYWRIGHT_NODEJS_PATH"), "/fake/existing/node")


if __name__ == "__main__":
    unittest.main()

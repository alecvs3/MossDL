"""Deterministic real-engine E2E regression suite.

Exercises the real EngineService + Rust transfer-core + Rust archive-worker
end-to-end against an in-process HTTP Range server so preflight, disk ledger,
download, integrity, archive extraction, missing-file checks, link unwrapping,
settings export/import, and teardown process cleanup are verified on every run.
"""
from __future__ import annotations

import base64
import hashlib
import http.server
import os
import socketserver
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path

from engine import rust_session
from engine.service import EngineService


class _RangeTestHandler(http.server.BaseHTTPRequestHandler):
    payloads: dict[str, tuple[bytes, dict[str, str]]] = {}

    def log_message(self, fmt, *args):  # pragma: no cover - silence server logs
        pass

    def do_HEAD(self):
        entry = self.payloads.get(self.path)
        if entry is None:
            self.send_response(404)
            self.end_headers()
            return
        data, extra = entry
        self.send_response(200)
        if not extra.get("_no_length"):
            self.send_header("Content-Length", str(len(data)))
        if not extra.get("_no_ranges"):
            self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Type", extra.get("Content-Type", "application/octet-stream"))
        self.end_headers()

    def do_GET(self):
        entry = self.payloads.get(self.path)
        if entry is None:
            self.send_response(404)
            self.end_headers()
            return
        data, extra = entry
        rng = self.headers.get("Range")
        if rng and rng.startswith("bytes=") and not extra.get("_no_ranges"):
            spec = rng[len("bytes="):].split(",")[0]
            start_s, end_s = spec.split("-", 1)
            start = int(start_s) if start_s else 0
            end = int(end_s) if end_s else len(data) - 1
            end = min(end, len(data) - 1)
            chunk = data[start : end + 1]
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
            self.send_header("Content-Length", str(len(chunk)))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            self.wfile.write(chunk)
        else:
            self.send_response(200)
            if not extra.get("_no_length"):
                self.send_header("Content-Length", str(len(data)))
            if not extra.get("_no_ranges"):
                self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Type", extra.get("Content-Type", "application/octet-stream"))
            self.end_headers()
            self.wfile.write(data)


class CoreRegressionsE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(prefix="mossdl_e2e_reg_")
        cls.root = Path(cls._tmp.name)
        cls.big_bytes = os.urandom(512 * 1024)
        cls.big_sha = hashlib.sha256(cls.big_bytes).hexdigest()
        cls.stream_bytes = os.urandom(64 * 1024)

        zip_path = cls.root / "sample.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("hello.txt", "hello mossdl e2e\n")
            zf.writestr("nested/data.bin", b"0123456789" * 64)
        cls.zip_bytes = zip_path.read_bytes()

        _RangeTestHandler.payloads = {
            "/big.bin": (cls.big_bytes, {}),
            "/stream.bin": (cls.stream_bytes, {"_no_length": "1", "_no_ranges": "1"}),
            "/sample.zip": (cls.zip_bytes, {"Content-Type": "application/zip"}),
        }
        cls.httpd = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _RangeTestHandler)
        cls.port = cls.httpd.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls._srv_thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls._srv_thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls._tmp.cleanup()

    def _wait_terminal(self, svc: EngineService, task_id: str, timeout: float = 30.0) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            snap = svc.dispatch("ui_snapshot", {})
            for task in snap.get("tasks", []):
                if task["id"] == task_id and task["state"] in ("completed", "failed", "cancelled", "needs_user"):
                    return task
            time.sleep(0.15)
        self.fail(f"Task {task_id} did not finish within {timeout}s")

    @unittest.skipIf(rust_session.find_transfer_core() is None, "transfer-core binary not built")
    def test_real_download_preflight_archive_missing_and_clean_teardown(self) -> None:
        data_dir = self.root / "engine_data"
        dl_dir = self.root / "downloads"
        data_dir.mkdir(parents=True, exist_ok=True)
        dl_dir.mkdir(parents=True, exist_ok=True)

        svc = EngineService(data_dir=data_dir)
        try:
            svc.dispatch("set_download_directory", {"directory": str(dl_dir)})

            # 1. get_download_directory parity includes disk ledger fields
            dir_info = svc.dispatch("get_download_directory", {})
            self.assertTrue(dir_info["valid"])
            self.assertIn("reserved_bytes", dir_info)
            self.assertIn("usable_bytes", dir_info)

            # 2. Multi-segment Range HTTP download + SHA-256 verification
            t_big = svc.dispatch("add_task", {"url": f"{self.base}/big.bin", "destination": str(dl_dir)})
            svc.dispatch("download_task", {"id": t_big["id"]})
            fin_big = self._wait_terminal(svc, t_big["id"])
            self.assertEqual(fin_big["state"], "completed", fin_big.get("error"))
            self.assertEqual(hashlib.sha256((dl_dir / "big.bin").read_bytes()).hexdigest(), self.big_sha)

            # 3. Streaming HTTP download (no Content-Length, no Accept-Ranges)
            t_stream = svc.dispatch("add_task", {"url": f"{self.base}/stream.bin", "destination": str(dl_dir)})
            svc.dispatch("download_task", {"id": t_stream["id"]})
            fin_stream = self._wait_terminal(svc, t_stream["id"])
            self.assertEqual(fin_stream["state"], "completed", fin_stream.get("error"))
            self.assertEqual((dl_dir / "stream.bin").read_bytes(), self.stream_bytes)

            # 4. 404 produces a clean failed state and releases disk ledger
            t_404 = svc.dispatch("add_task", {"url": f"{self.base}/missing.bin", "destination": str(dl_dir)})
            svc.dispatch("download_task", {"id": t_404["id"]})
            fin_404 = self._wait_terminal(svc, t_404["id"])
            self.assertEqual(fin_404["state"], "failed")
            self.assertTrue(fin_404.get("error"))

            # 5. Missing-file detection
            (dl_dir / "stream.bin").unlink()
            missing = svc.dispatch("find_missing_tasks", {})
            self.assertIn(t_stream["id"], missing["missing_ids"])

            # 6. ZIP download + auto-extract
            t_zip = svc.dispatch("add_task", {"url": f"{self.base}/sample.zip", "destination": str(dl_dir)})
            svc.dispatch("download_task", {"id": t_zip["id"]})
            fin_zip = self._wait_terminal(svc, t_zip["id"])
            self.assertEqual(fin_zip["state"], "completed", fin_zip.get("error"))
            # Extraction starts once the download counts as completed.
            deadline = time.monotonic() + 15
            while not any(p.name == "hello.txt" for p in dl_dir.rglob("*")):
                self.assertLess(time.monotonic(), deadline, svc.store.list_archive_jobs())
                time.sleep(0.05)

            # 7. Wrapped link unwrapping (thunder://)
            fresh_url = f"{self.base}/unwrapped-fresh.bin"
            wrapped = "thunder://" + base64.b64encode(f"AA{fresh_url}ZZ".encode()).decode()
            unwrapped = svc.dispatch("import_links_from_text", {"text": wrapped})
            self.assertEqual(unwrapped["urls"], [fresh_url])

            # 8. Settings export/import round-trip
            exported = svc.dispatch("settings_export", {})
            preview = svc.dispatch("settings_import_preview", {"bundle": exported["bundle"]})
            self.assertEqual(preview["diffs"], [])
        finally:
            svc.close()

        # 9. EngineService.close() must terminate the transfer-core daemon cleanly
        self.assertIsNone(rust_session.session()._process)


if __name__ == "__main__":
    unittest.main()

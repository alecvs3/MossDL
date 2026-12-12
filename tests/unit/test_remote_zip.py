"""Unit tests for HTTP Range partial-ZIP extraction."""

from __future__ import annotations

import contextvars
import http.server
import io
import os
import re
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from engine import remote_zip, route_http
from engine.camoufox_manager import is_stripped_member  # noqa: E402
from engine.clearcote_manager import is_clearcote_stripped_member  # noqa: E402
from engine.remote_zip import RangeNotSupportedError, extract_remote_zip_filtered  # noqa: E402

_RANGE_RE = re.compile(r"^bytes=(\d+)-(\d*)$")


def _make_range_server(payload: bytes, *, honor_range: bool = True) -> tuple[http.server.HTTPServer, str]:
    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            rng = self.headers.get("Range")
            if honor_range and rng:
                m = _RANGE_RE.match(rng.strip())
                if m:
                    start = int(m.group(1))
                    end = int(m.group(2)) if m.group(2) else len(payload) - 1
                    end = min(end, len(payload) - 1)
                    chunk = payload[start : end + 1]
                    self.send_response(206)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
                    self.send_header("Content-Length", str(len(chunk)))
                    self.end_headers()
                    self.wfile.write(chunk)
                    return
            self.send_response(200)
            self.send_header("Content-Type", "application/zip")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{port}/archive.zip"


class RemoteZipTests(unittest.TestCase):
    def test_partial_zip_skips_fonts_over_the_wire(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            zip_path = tmp_path / "camoufox.zip"
            # Put a 2 MiB incompressible random font blob between kept files.
            giant_font = os.urandom(2 * 1024 * 1024)
            exe_bytes = b"MZ-camoufox-core-binary" * 200
            omni_bytes = b"OMNI-DATA-" * 300

            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_STORED) as zf:
                zf.writestr("camoufox.exe", exe_bytes)
                zf.writestr("fonts/AppleColorEmoji.ttc", giant_font)
                zf.writestr("addons/UBO/manifest.json", b'{"name":"uBO"}')
                zf.writestr("browser/omni.ja", omni_bytes)

            archive_bytes = zip_path.read_bytes()
            srv, url = _make_range_server(archive_bytes, honor_range=True)
            try:
                out_dir = tmp_path / "extracted"
                progress_events: list[int] = []
                summary = extract_remote_zip_filtered(
                    url,
                    out_dir,
                    is_stripped_member,
                    progress_callback=lambda pct, msg: progress_events.append(pct),
                )
            finally:
                srv.shutdown()
                srv.server_close()

            self.assertEqual(summary["extracted"], 2)
            self.assertEqual(summary["skipped"], 2)
            # We must have skipped the 2 MiB font payload over the wire!
            self.assertLess(summary["bytes_fetched"], len(archive_bytes) // 3)
            self.assertEqual((out_dir / "camoufox.exe").read_bytes(), exe_bytes)
            self.assertEqual((out_dir / "browser/omni.ja").read_bytes(), omni_bytes)
            self.assertFalse((out_dir / "fonts").exists())
            self.assertFalse((out_dir / "addons").exists())
            self.assertTrue(progress_events)

    def test_raises_range_not_supported_when_origin_returns_200(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            zip_path = tmp_path / "small.zip"
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("camoufox.exe", b"MZ")
            srv, url = _make_range_server(zip_path.read_bytes(), honor_range=False)
            try:
                with self.assertRaises(RangeNotSupportedError):
                    extract_remote_zip_filtered(url, tmp_path / "out", is_stripped_member)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_parallel_large_member_keeps_route_and_skips_locales(self) -> None:
        archive = io.BytesIO()
        binary = os.urandom(1024 * 1024)
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("chrome.exe", binary)
            zf.writestr("locales/fr.pak", os.urandom(2 * 1024 * 1024))
            zf.writestr("locales/en-US.pak", b"English")

        srv, url = _make_range_server(archive.getvalue())
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        barrier = threading.Barrier(3, timeout=5)
        original = remote_zip._RemoteRangeFile._fetch
        progress = []

        def fetch(reader, start, end, on_chunk):
            if on_chunk:
                self.assertEqual(route_http.active_proxy(), "http://task-route")
                if start < 3 * 256 * 1024:
                    barrier.wait()
            return original(reader, start, end, on_chunk)

        with tempfile.TemporaryDirectory() as tmp, patch.object(remote_zip, "_RANGE_BYTES", 256 * 1024), \
                patch.object(remote_zip._RemoteRangeFile, "_fetch", fetch):
            out = Path(tmp)
            real_open = route_http.urlopen

            def local_open(req, timeout):
                return real_open(req, timeout, proxy=None)

            def extract():
                route_http.bind_task_route("http://task-route")
                return extract_remote_zip_filtered(
                    url, out, is_clearcote_stripped_member,
                    progress_callback=lambda pct, msg: progress.append(pct),
                )

            with patch.object(route_http, "urlopen", local_open):
                summary = contextvars.copy_context().run(extract)
            self.assertEqual((out / "chrome.exe").read_bytes(), binary)
            self.assertEqual((out / "locales/en-US.pak").read_bytes(), b"English")
            self.assertFalse((out / "locales/fr.pak").exists())
            self.assertLess(summary["bytes_fetched"], 2 * 1024 * 1024)
            self.assertEqual(progress, sorted(progress))
            self.assertEqual(progress[-1], 90)

    def test_rejects_incorrect_or_truncated_range_before_extraction(self) -> None:
        reader = remote_zip._RemoteRangeFile("https://example.invalid/test.zip", 20)
        for header in ("bytes 1-10/20", "bytes 0-9/20"):
            with self.subTest(header=header):
                response = io.BytesIO(b"short")
                response.status = 206
                response.headers = {"Content-Range": header}
                with patch.object(route_http, "urlopen", return_value=response), self.assertRaises(OSError):
                    reader.prefetch(0, 9)

    def test_clearcote_strip_filter(self) -> None:
        self.assertTrue(is_clearcote_stripped_member("locales/fr.pak"))
        self.assertTrue(is_clearcote_stripped_member("clearcote/locales/zh-CN.pak"))
        self.assertTrue(is_clearcote_stripped_member("VkLayer_khronos_validation.dll"))
        self.assertFalse(is_clearcote_stripped_member("locales/en-US.pak"))
        self.assertFalse(is_clearcote_stripped_member("chrome.exe"))


if __name__ == "__main__":
    unittest.main()

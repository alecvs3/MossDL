"""Unit tests for HTTP Range partial-ZIP extraction."""

from __future__ import annotations

import http.server
import os
import re
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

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

    def test_clearcote_strip_filter(self) -> None:
        self.assertTrue(is_clearcote_stripped_member("locales/fr.pak"))
        self.assertTrue(is_clearcote_stripped_member("clearcote/locales/zh-CN.pak"))
        self.assertTrue(is_clearcote_stripped_member("VkLayer_khronos_validation.dll"))
        self.assertFalse(is_clearcote_stripped_member("locales/en-US.pak"))
        self.assertFalse(is_clearcote_stripped_member("chrome.exe"))


if __name__ == "__main__":
    unittest.main()

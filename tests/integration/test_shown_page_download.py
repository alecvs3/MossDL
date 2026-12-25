"""A link the user reached on a shown page downloads with the visit it belongs to."""
import tempfile
import time
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest import mock

from engine import page_window as pw
from engine.rust_session import find_transfer_core
from engine.service import EngineService
from tests.chaos.helpers import wait_until
from tests.local_site import serve

DATA = bytes(range(256)) * 512


class Site(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        mine = "pressed=1" in self.headers.get("Cookie", "") and self.headers.get("Referer", "").endswith("/page") \
            and self.headers.get("User-Agent") == "Shown browser"
        self.send_response(200 if mine else 403)
        self.send_header("Content-Length", str(len(DATA) if mine else 0))
        self.end_headers()
        if mine and self.command == "GET":
            self.wfile.write(DATA)

    do_HEAD = do_GET

    def log_message(self, *_args) -> None:
        pass


@unittest.skipUnless(find_transfer_core(), "transfer-core is not built")
class ShownPageDownloadTests(unittest.TestCase):
    def test_cookies_browser_and_page_of_the_visit_go_with_the_download(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        service = EngineService(str(Path(folder.name) / "data"))
        self.addCleanup(service.close)
        base, out = serve(self, Site), Path(folder.name) / "out"
        service.page_windows._keep(pw.Find(f"{base}/tool.bin", f"{base}/page", {"pressed": "1"}, "Shown browser"))
        task = service.dispatch("add_task", {"url": f"{base}/tool.bin", "destination": str(out), "referrer": f"{base}/page"})
        service.dispatch("download_task", {"id": task["id"]})
        get = lambda: service.store.get(task["id"])
        wait_until(lambda: get().state in {"completed", "failed", "needs_user"}, timeout=30)
        self.assertEqual(get().state, "completed", get().error)
        self.assertEqual((out / "tool.bin").read_bytes(), DATA)

    def test_a_visit_is_forgotten_when_its_link_has_gone_stale(self) -> None:
        windows = pw.PageWindows(None)
        windows._keep(pw.Find("https://files.example/a.zip", "https://site.example/", at=time.monotonic() - pw.FIND_SECONDS - 1))
        self.assertIsNone(windows.visit_of("https://files.example/a.zip"))
        windows._keep(pw.Find("https://files.example/b.zip", "https://site.example/"))
        self.assertEqual(list(windows._finds), ["https://files.example/b.zip"])
        with mock.patch.object(pw, "FIND_SECONDS", 0.0):
            self.assertIsNone(windows.visit_of("https://files.example/b.zip"))


if __name__ == "__main__":
    unittest.main()

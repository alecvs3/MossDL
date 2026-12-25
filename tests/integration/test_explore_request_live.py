"""Request search through the real engine service and Rust helper, against a loopback site."""
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from tempfile import TemporaryDirectory

from engine.rust_session import find_transfer_core

FILLER = "".join(f"<p>Sample Tool keeps your notes tidy, part {i}.</p>" for i in range(20))


def page(title: str, body: str) -> str:
    return f"<html><head><title>{title}</title></head><body><nav><a href='/'>Home</a><a href='/about'>About</a></nav><main>{FILLER}{body}</main></body></html>"


PAGES = {
    "/": page("Sample Tool", "<a href='/features'>Features</a><a href='/news'>News</a><a href='/downloads'>Downloads</a>"),
    "/features": page("Features", "<a href='/downloads'>Get it</a>"),
    "/news": page("News", "<a href='/news/1'>Sample Tool 2.4 released</a>"),
    "/about": page("About", "<p>Us.</p>"),
    "/downloads": page("Downloads", "<ul>"
        "<li><a href='/files/sampletool-2.4-win64-setup.exe'>Windows installer</a></li>"
        "<li><a href='/files/sampletool-2.4-win64-portable.zip'>Windows portable</a></li>"
        "<li><a href='/files/sampletool-2.4-macos.dmg'>macOS</a></li>"
        "<li><a href='/files/sampletool-2.4-amd64.deb'>Linux</a></li>"
        "<li><a href='/files/sampletool-2.3-macos.dmg'>macOS, previous version</a></li></ul>"),
}


class Handler(BaseHTTPRequestHandler):
    opened: list[str] = []

    def do_GET(self) -> None:
        path = self.path.split("?")[0]
        Handler.opened.append(path)
        body = PAGES.get(path, "missing").encode()
        self.send_response(200 if path in PAGES else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args) -> None:
        return


@unittest.skipUnless(find_transfer_core(), "transfer-core is not built")
class ExploreRequestLiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        from engine.service import EngineService
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}/"
        cls.folder = TemporaryDirectory(ignore_cleanup_errors=True)
        cls.service = EngineService(cls.folder.name)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.service.close()
        cls.server.shutdown()
        cls.server.server_close()
        cls.folder.cleanup()

    def ask(self, request: str, on: bool = True) -> dict:
        Handler.opened = []
        self.service.dispatch("ui_settings_update", {"settings": {"general": {"exploreRequest": on}}})
        return self.service.dispatch("crawl_page_matrix", {"url": self.url, "request": request, "explore_progress_id": "t"})

    def test_finds_the_described_file_on_another_page(self) -> None:
        for request, name in [("Sample Tool for Mac", "sampletool-2.4-macos.dmg"),
                              ("Sample Tool portable for Windows", "sampletool-2.4-win64-portable.zip"),
                              ("Sample Tool for Linux", "sampletool-2.4-amd64.deb")]:
            with self.subTest(request=request):
                out = self.ask(request)
                self.assertNotIn("pick_unavailable", out)
                top = out["elements"][0]
                self.assertTrue(top["target_url"].endswith(name), [(e["target_url"], e.get("chance")) for e in out["elements"][:5]])
                self.assertIn("/downloads", top["found_on"])
                self.assertGreater(top["chance"], out["elements"][1].get("chance", 0))
                self.assertLessEqual(len(out["pick"]["pages"]), 8)

    def test_setting_off_or_blank_is_todays_single_page(self) -> None:
        for request, on in (("Sample Tool for Mac", False), ("", True)):
            out = self.ask(request, on)
            self.assertNotIn("pick", out)
            self.assertNotIn("/downloads", Handler.opened)
            self.assertFalse(any("chance" in e for e in out["elements"]))


if __name__ == "__main__":
    unittest.main()

"""The user presses through a made-up host's page inside MossDL; adverts stay out and nothing is pressed for them."""
from __future__ import annotations

import time
import unittest
import unittest.mock
from http.server import BaseHTTPRequestHandler

from engine import page_window as pw
from engine.browser_solver import BrowserSolver
from engine.clearcote_manager import get_clearcote_executable
from tests.local_site import serve

BOX = "position:absolute;left:100px;width:300px;height:60px"
PAGES = {
    # The button is far down; the first press on the page also opens an advert from another site.
    "/file/made-up": f"""<body style="margin:0;height:2500px"><button style="{BOX};top:300px"
        onclick="window.open('http://127.0.0.1:' + location.port + '/advert.zip'); location.href='/step2'">Continue</button></body>""",
    "/step2": f"""<body style="margin:0;height:2500px"><a style="{BOX};top:1500px" href="/get/tool.zip" onclick="document.cookie='pressed=1'">Download</a></body>""",
    "/form": f"""<form method=post action="/post/tool.zip"><button style="{BOX};top:300px">Download</button></form>""",
    "/blob": f"""<button style="{BOX};top:300px" onclick="const a=document.createElement('a');a.href=window.URL.createObjectURL(new Blob(['x']));a.download='x.zip';a.click()">x</button>""",
    "/moves": f"""<button id=b style="{BOX};top:300px" onclick="document.title='pressed'">Download</button>
        <script>window.addEventListener('wheel', () => {{ b.style.top = '500px'; b.style.background = 'black'; }})</script>""",
}
asked: list[tuple[str, str]] = []


class Site(BaseHTTPRequestHandler):
    def _send(self, kind: str, body: bytes, **headers: str) -> None:
        self.send_response(200)
        for name, value in {"Content-Type": kind, "Content-Length": str(len(body)), **headers}.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802
        asked.append((self.headers["Host"].split(":")[0], self.path))
        if self.path.endswith(".zip"):
            self._send("application/zip", b"PK\x03\x04", Content_Disposition='attachment; filename="tool.zip"')
        else:
            self._send("text/html", PAGES.get(self.path, "").encode())

    def do_POST(self) -> None:  # noqa: N802
        self._send("application/zip", b"PK\x03\x04", Content_Disposition='attachment; filename="tool.zip"')

    def log_message(self, *_args) -> None:
        pass


@unittest.skipUnless(get_clearcote_executable(), "Clearcote is not installed")
class PageWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.solver = BrowserSolver()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.solver.close()

    def setUp(self) -> None:
        asked.clear()
        self.base = serve(self, Site).replace("127.0.0.1", "localhost")  # so that 127.0.0.1 is another site
        self.windows = pw.PageWindows(None, self.solver)
        self.addCleanup(self.windows.close)

    def show(self, path: str) -> None:
        self.session = self.windows.open(self.base + path)["session"]
        self.view = {"version": 0}
        self.until(lambda view: view["state"] == pw.OPEN and self.seen)

    def until(self, ready, seconds: float = 30.0) -> dict:
        ends = time.monotonic() + seconds
        while time.monotonic() < ends:
            self.view = self.windows.look(self.session, self.view["version"])
            self.seen = self.view["version"] if self.view.get("image") else getattr(self, "seen", 0)
            if ready(self.view):
                return self.view
        self.fail(f"never got there: { {k: v for k, v in self.view.items() if k != 'image'} }")

    def press(self, x: int, y: int, version: int | None = None) -> None:
        shares = {"x": x / pw.VIEWPORT["width"], "y": y / pw.VIEWPORT["height"]}
        self.assertTrue(self.windows.do(self.session, "press", version=version or self.view["version"], **shares)["done"])

    def quiet(self) -> None:
        """Until the page has stopped changing."""
        last = self.view["version"]
        while self.windows.look(self.session, last)["version"] != last or time.sleep(1.2) or self.windows.look(self.session, last)["version"] != last:
            last = self.windows.look(self.session, last)["version"]
        self.view["version"] = last

    def test_presses_and_scrolling_lead_to_the_file_and_the_advert_does_not(self) -> None:
        self.show("/file/made-up")
        self.press(250, 330)
        self.until(lambda _view: ("localhost", "/step2") in asked)
        self.quiet()
        self.assertTrue(self.view and self.windows.look(self.session)["can_go_back"])
        self.windows.do(self.session, "scroll", x=0.5, y=0.5, by=1300)
        self.quiet()
        self.press(250, 230)
        self.until(lambda view: view["state"] == pw.FOUND)
        self.assertEqual(self.view["found"], {"url": self.base + "/get/tool.zip", "page": self.base + "/step2"})
        find = self.windows.visit_of(self.base + "/get/tool.zip")
        self.assertEqual((find.address, find.page, find.cookies), (self.base + "/get/tool.zip", self.base + "/step2", {"pressed": "1"}))
        self.assertIn("Mozilla", find.user_agent)
        self.assertNotIn(("127.0.0.1", "/advert.zip"), asked)

    def test_a_press_on_a_picture_that_is_out_of_date_is_not_passed_on(self) -> None:
        self.show("/moves")
        self.quiet()
        old = self.view["version"]
        self.windows.do(self.session, "scroll", x=0.5, y=0.5, by=100)
        self.quiet()
        self.press(250, 330, version=old)
        self.assertEqual(self.until(lambda view: view["notice"])["notice"], "changed")

    def test_files_that_only_the_page_itself_can_fetch_go_to_the_users_browser(self) -> None:
        for path in ("/form", "/blob"):
            with self.subTest(path):
                self.show(path)
                self.quiet()
                self.press(250, 330)
                self.assertEqual(self.until(lambda view: view["state"] != pw.OPEN)["reason"], "own_browser_only")
                self.assertIsNone(self.view["found"])

    def test_the_page_closes_when_nobody_looks_or_another_one_opens(self) -> None:
        self.show("/moves")
        first = self.windows._current
        with unittest.mock.patch.object(pw, "UNWATCHED_SECONDS", 0.5):
            ends = time.monotonic() + 10
            while first.state == pw.OPEN and time.monotonic() < ends:
                time.sleep(0.1)
        self.assertEqual((first.state, first.reason), (pw.CLOSED, "nobody is looking"))
        self.show("/moves")
        second = self.windows._current
        self.show("/form")
        self.assertEqual((second.state, self.windows.look(second.id)["state"]), (pw.CLOSED, pw.CLOSED))


if __name__ == "__main__":
    unittest.main()

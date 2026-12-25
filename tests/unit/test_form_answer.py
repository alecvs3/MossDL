"""A form button is followed as one visit: to the page its answer opens, without its cookies getting lost on the way."""
import asyncio
import http.server
import threading
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from engine import explore_visits
from engine.explore_session import HopSession
from engine.form_answer import checked_form
from engine.http_client import clearance_cache
from engine.shortlink_resolver import RecursiveShortlinkResolver

OTHERS = "".join(f'<a href="/other-game-{n}-free-download">Other Game {n} Free Download</a>' for n in range(20))
ANSWER = f"""<html><head><title>Game - Download</title><link rel="dns-prefetch" href="https://challenges.cloudflare.com"></head><body>
<button>alpha</button><button>beta</button><section hidden><a href="https://gofile.io/d/AbC123">Game.zip</a></section>
<section hidden><a href="https://datanodes.to/abc123def456/Game.zip">Game.zip</a></section>{OTHERS}</body></html>"""


class Site(http.server.BaseHTTPRequestHandler):
    """Answers the form with two cookies and shows the choices only to the visit that has both."""

    def _send(self, status, body="", *headers):
        self.send_response(status)
        for name, value in (("Content-Type", "text/html"), *headers):
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body.encode())))
        self.end_headers()
        self.wfile.write(body.encode())

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self._send(302, "", ("Location", "/download"), ("Set-Cookie", "csrf=one; Path=/"), ("Set-Cookie", "visit=two; Path=/; HttpOnly"))

    def do_GET(self):
        cookies = "; ".join(self.headers.get_all("Cookie") or [])
        if self.path == "/download":
            self._send(200, ANSWER) if "csrf=one" in cookies and "visit=two" in cookies else self._send(302, "", ("Location", "/"))
        else:
            self._send(200, f"<html><title>Home</title><body>{OTHERS}<div class='cf-turnstile' data-sitekey='x'></div></body></html>")

    def log_message(self, *args):
        pass


class FormButton(unittest.TestCase):
    def setUp(self):
        clearance_cache.clear()
        explore_visits._visits.clear()
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.site = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def follow(self, session):
        captcha = MagicMock()
        captcha.request_solution = AsyncMock(side_effect=AssertionError("there is no check to solve"))
        resolver = RecursiveShortlinkResolver(captcha, flaresolverr=MagicMock(is_available=lambda: False))
        with patch.object(RecursiveShortlinkResolver, "_is_terminal_target", return_value=False), \
                patch("engine.shortlink_resolver.is_safe_external_url", side_effect=lambda url, *_a, **_kw: url.startswith("http")):  # this PC is refused
            return asyncio.run(resolver.resolve_chain(f"{self.site}/download", method="POST", form_data={"id": "1"},
                                                      source_url=f"{self.site}/game", session=session))

    def test_it_ends_on_the_page_with_the_choices(self):
        visit = HopSession()
        final, hops = self.follow(visit)
        self.assertEqual(final, f"{self.site}/download")
        self.assertIsNone(hops[-1].error)
        self.assertEqual(visit.cookies_for(final), {"csrf": "one", "visit": "two"})

    def test_sent_home_it_says_so_and_solves_nothing(self):
        final, hops = self.follow(None)
        self.assertEqual((final.rstrip("/"), hops[-1].strategy), (self.site, "led_back"))
        self.assertIn("home page", hops[-1].error)


class Checks(unittest.TestCase):
    def test_only_a_real_widget_is_a_check(self):
        found = RecursiveShortlinkResolver()._detect_captcha
        for page in ('<link rel="dns-prefetch" href="https://challenges.cloudflare.com">', "<style>.cf-turnstile{margin:0}</style>"):
            self.assertIsNone(found(page, "https://games.example.test/", None), page)
        for page in ('<div class="cf-turnstile" data-sitekey="k"></div>', "<title>Just a moment...</title>",
                     '<script>turnstile.render("#x", {})</script>', '<iframe src="https://challenges.cloudflare.com/x"></iframe>'):
            self.assertIsNotNone(found(page, "https://games.example.test/", None), page)

    def test_the_answer_goes_to_the_form_around_the_check(self):
        search = '<form action="/search"><input name="q"></form>'
        plain = '<form method="post" action="/go"><input name="a"></form>'
        guarded = '<form action="/checked"><div class="cf-turnstile"></div></form>'
        self.assertEqual(checked_form(search + plain + guarded), guarded)
        self.assertEqual(checked_form(search + plain), plain)
        self.assertEqual(checked_form(search), search)


if __name__ == "__main__":
    unittest.main()

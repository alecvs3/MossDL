"""A followed form and the page it opens are one visit: its cookies go on with it, and to nobody else."""
import http.server
import threading
import time
import unittest
from unittest.mock import patch

from engine import explore_visits, http_client
from engine.explore_auth import ExploreAuth
from engine.explore_session import HopSession
from engine.http_client import HttpStreamAdapter, clearance_cache

FORM = "https://games.example.test/download"
TWO = [("Content-Type", "text/html"), ("Set-Cookie", "csrf=one; Path=/; Expires=Wed, 01 Jan 2070 00:00:00 GMT"), ("Set-Cookie", "visit=two; Path=/; HttpOnly")]


class _Headers(dict):
    """Like curl_cffi: items() joins repeated headers."""

    def __init__(self, pairs):
        super().__init__()
        self.pairs = pairs
        for k, v in pairs:
            self[k] = f"{self[k]}, {v}" if k in self else v

    def multi_items(self):
        return self.pairs


class _Answer:
    status_code = 200
    headers = _Headers(TWO)

    def iter_content(self):
        yield b"<html></html>"


def visit_with(*lines, url=FORM):
    visit = HopSession()
    visit.record_response(url, [("Set-Cookie", line) for line in lines])
    return visit


class Cookies(unittest.TestCase):
    def setUp(self):
        clearance_cache.clear()
        explore_visits._visits.clear()

    tearDown = setUp

    def test_every_cookie_of_a_streamed_answer_is_kept(self):
        answer = HttpStreamAdapter(_Answer(), FORM)
        self.assertEqual(len(answer.headers.get_all("Set-Cookie")), 2)
        self.assertEqual(answer.headers.get_all("Content-Type"), ["text/html"])
        visit = HopSession()
        visit.record_response(FORM, answer.headers)
        self.assertEqual(visit.cookies_for(FORM), {"csrf": "one", "visit": "two"})

    def test_cookies_keep_their_host_path_and_expiry(self):
        visit = visit_with("host=1; Path=/", "wide=2; Domain=example.test; Path=/", "deep=3; Path=/files", "old=4; Path=/; Max-Age=0",
                           "other=5; Domain=elsewhere.test; Path=/", "safe=6; Path=/; Secure")
        self.assertEqual(visit.cookies_for(FORM), {"host": "1", "wide": "2", "safe": "6"})
        self.assertEqual(visit.cookies_for("https://games.example.test/files/a"), {"host": "1", "wide": "2", "deep": "3", "safe": "6"})
        self.assertEqual(visit.cookies_for("https://cdn.example.test/"), {"wide": "2"})
        self.assertEqual(visit.cookies_for("http://games.example.test/"), {"host": "1", "wide": "2"})
        self.assertEqual(visit.cookies_for("https://a.games.example.test/"), {"wide": "2"}, "no Domain: that host only")
        self.assertEqual(visit.cookies_for("https://elsewhere.test/"), {})
        domains = {c["name"]: (c["domain"], c["path"]) for c in visit.browser_cookies()}
        self.assertEqual(domains["host"], ("games.example.test", "/"))
        self.assertEqual(domains["wide"], (".example.test", "/"))

    def test_the_next_page_of_the_same_visit_gets_them_and_nothing_else_does(self):
        explore_visits.keep_visit(FORM, FORM, visit_with("visit=two; Path=/"))
        self.assertIsNone(explore_visits.visit_for("", FORM), "typed by hand: a new visit")
        self.assertIsNone(explore_visits.visit_for("https://games.example.test/other", FORM))
        self.assertIsNone(explore_visits.visit_for(FORM, "https://games.example.test/other"))
        self.assertIsNone(clearance_cache.get_clearance(FORM))
        auth = ExploreAuth(visit=explore_visits.visit_for(FORM, FORM))
        self.assertIn("visit=two", auth.http_headers(FORM, {})["Cookie"])
        self.assertEqual([c["name"] for c in auth.playwright_cookies(FORM)], ["visit"])
        self.assertNotIn("Cookie", auth.http_headers("https://host.example.org/x", {}))
        self.assertTrue(auth.is_empty, "a visit is no sign-in and is never saved as one")

    def test_a_visit_ends(self):
        explore_visits.keep_visit(FORM, FORM, visit_with("visit=two; Path=/"))
        with patch("engine.explore_visits.time.monotonic", return_value=time.monotonic() + explore_visits.KEEP_SECONDS + 1):
            self.assertIsNone(explore_visits.visit_for(FORM, FORM))
        for number in range(explore_visits.MAX_VISITS + 5):
            explore_visits.keep_visit(FORM, f"{FORM}/{number}", visit_with("visit=two; Path=/"))
        self.assertEqual(len(explore_visits._visits), explore_visits.MAX_VISITS)

    def test_another_route_is_another_visit(self):
        explore_visits.keep_visit(FORM, FORM, visit_with("visit=two; Path=/"))
        with patch("engine.explore_visits._current_route", return_value="socks5://127.0.0.1:9"):
            self.assertIsNone(explore_visits.visit_for(FORM, FORM))

    def test_the_newer_of_a_passed_check_and_the_visit_wins(self):
        clearance_cache.set_clearance(FORM, {"visit": "old", "cf_clearance": "ok"}, "UA")
        time.sleep(0.02)
        auth = ExploreAuth(visit=visit_with("visit=new; Path=/"))
        self.assertEqual(auth.merged_cookies(FORM), {"visit": "new", "cf_clearance": "ok"})
        self.assertEqual({c["name"]: c["value"] for c in auth.playwright_cookies(FORM)}, {"visit": "new", "cf_clearance": "ok"})
        time.sleep(0.02)
        clearance_cache.set_clearance(FORM, {"visit": "newest"}, "UA")
        self.assertEqual(auth.merged_cookies(FORM), {"visit": "newest"})
        self.assertEqual({c["name"]: c["value"] for c in auth.playwright_cookies(FORM)}, {"visit": "newest"})

    def test_values_stay_out_of_the_log(self):
        with patch("engine.explore_visits.telemetry_bus.record") as record:
            explore_visits.keep_visit(FORM, FORM, visit_with("visit=topsecret; Path=/"))
            explore_visits.visit_for(FORM, FORM)
        self.assertEqual(record.call_count, 2)
        self.assertNotIn("topsecret", str(record.call_args_list))


class OneValuePerName(unittest.TestCase):
    def test_the_callers_cookie_replaces_a_stale_one(self):
        class Echo(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write("; ".join(self.headers.get_all("Cookie") or []).encode())

            def log_message(self, *args):
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Echo)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/"
        try:
            clearance_cache.set_clearance(url, {"sid": "old", "cf": "ok"}, "UA")
            for stream in (True, False):
                body = http_client.request("GET", url, headers={"User-Agent": "UA", "Cookie": "sid=new"}, stream=stream).read()
                self.assertEqual(sorted(body.decode().split("; ")), ["cf=ok", "sid=new"], f"stream={stream}")
        finally:
            clearance_cache.clear()
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()

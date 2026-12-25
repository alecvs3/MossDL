"""A passed check that opens an ordinary page: carry on from that page, never solve again for the same step, stop once."""
import asyncio
import http.server
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from engine import page_visit
from engine.browser_solver import solver_daemon
from engine.errors import NeedsUser
from engine.media_hydrator import cache_solved_html
from engine.service import EngineService
from engine.shortlink_resolver import HopResult, RecursiveShortlinkResolver
from engine.timer_detector import TimerDetector

LINK = "https://link.films.test/download/abc123"
GATE = "https://news.gate.test/r/one-time"
CHECK = """<html><head><title>Just a moment...</title><meta http-equiv="refresh" content="360"></head><body>
<script src="/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1?ray=1"></script></body></html>"""
# The shape of the real page: three buttons shown in turn, a wait, its own check, and adverts around them.
PAGE = """<html><head><title>Films - Get Your Link</title><link rel="preconnect" href="https://challenges.cloudflare.com"></head><body>
<a href="/">Home</a><a href="//adverts.test/4/1/?bnr=1" target="_blank"></a><h1>Get Your Link</h1>
<div class="counter-wrapper hidden"><div id="counter">6</div>seconds</div>
<div class="hidden"><div class="cf-turnstile" data-sitekey="0x4AAA"></div></div>
<button id="generateBtn">Generate Link</button><button id="continueBtn" class="hidden">Continue to Step 2</button>
<button id="goToLinkBtn" class="hidden">Go to Link</button></body></html>"""
PLAIN = '<html><head><title>Your file is ready</title></head><body><a href="https://pixeldrain.com/u/abcd1234">Download</a>' + " " * 200 + "</body></html>"


class Chain(unittest.TestCase):
    def run_chain(self, behind, **options):
        verifier = mock.Mock()
        solves = []

        async def solve(challenge):
            solves.append(challenge.params["page_url"])
            cache_solved_html(GATE, behind)
            return {"token": "t", "page_url": GATE + "?__cf_chl_tk=x"}

        def fetch(url):
            return ((302, "text/html", {"location": GATE}, "", url) if url == LINK
                    else (403, "text/html; charset=utf-8", {}, CHECK, url))

        resolver = RecursiveShortlinkResolver()
        resolver.http_fetcher = fetch
        resolver.captcha_manager = SimpleNamespace(request_solution=solve, verifier=verifier)
        url, hops = asyncio.run(resolver.resolve_chain(LINK, **options))
        return url, [h.strategy for h in hops], solves, verifier

    def test_a_page_with_buttons_is_handed_on_after_one_check(self):
        url, steps, solves, verifier = self.run_chain(PAGE)
        self.assertEqual((url, steps), (GATE, ["http_redirect", "captcha_solved", "page_needs_press"]))
        self.assertEqual(solves, [GATE])
        verifier.accept.assert_called_once()
        verifier.reject.assert_not_called()

    def test_a_link_on_the_page_is_read_without_another_visit(self):
        url, steps, solves, _ = self.run_chain(PLAIN)
        self.assertEqual((url, len(solves)), ("https://pixeldrain.com/u/abcd1234", 1))
        self.assertIn("html_extract", steps)

    def test_a_page_that_is_still_the_check_was_not_passed(self):
        _, steps, _, verifier = self.run_chain(CHECK + " " * 200)
        verifier.accept.assert_not_called()
        self.assertNotIn("page_needs_press", steps)

    def test_no_check_is_solved_once_the_attempts_are_used(self):
        _, steps, solves, _ = self.run_chain(PAGE, allow_captcha=False)
        self.assertEqual((steps[-1], solves), ("captcha_failed", []))

    def test_the_checks_own_reload_is_no_countdown(self):
        self.assertEqual(TimerDetector.detect_candidates(CHECK), [])
        waiting = '<meta http-equiv="refresh" content="15; url=/go">'
        self.assertEqual([c.seconds for c in TimerDetector.detect_candidates(waiting)], [15])


def hop(strategy, captcha=False):
    return SimpleNamespace(strategy=strategy, captcha_encountered=captcha)


class Download(unittest.TestCase):
    def setUp(self):
        self.task = SimpleNamespace(source_url=LINK, browser_context={"kept": 1}, completed_bytes=0)
        self.passed = [hop("http_redirect"), hop("captcha_solved", True), hop("page_needs_press")]

    def press(self, hops, **result):
        solver = mock.Mock()
        solver.follow_download_sync.return_value = result
        return asyncio.run(page_visit.press_through(self.task, GATE, hops, LINK, solver)), solver

    def test_the_file_or_host_behind_the_page_is_returned(self):
        found, solver = self.press(self.passed, direct_url="https://cdn.test/film.mkv", final_url=GATE)
        self.assertEqual(found, "https://cdn.test/film.mkv")
        self.assertEqual(solver.follow_download_sync.call_args.kwargs["referer"], "https://link.films.test/")
        found, _ = self.press(self.passed, plugin_provider="pixeldrain", final_url="https://pixeldrain.com/u/abcd1234")
        self.assertEqual(found, "https://pixeldrain.com/u/abcd1234")

    def test_a_page_that_leads_nowhere_stops_with_the_reason(self):
        with self.assertRaises(NeedsUser) as stopped:
            self.press(self.passed, final_url=GATE, error="no buttons left")
        self.assertEqual(stopped.exception.action, "browser_handoff")
        self.assertIn("news.gate.test opens a page, not the file, and pressing its buttons did not lead to the file (no buttons left)",
                      str(stopped.exception))

    def test_a_link_known_to_be_a_page_is_never_tried_as_a_file(self):
        for hops in ([hop("captcha_failed")], [hop("captcha_solved", True), hop("loop_detected")]):
            with self.assertRaises(NeedsUser):
                self.press(hops)
        self.assertIsNone(self.press([hop("http_redirect")])[0])
        self.assertIsNone(self.press([hop("loop_detected")])[0])
        self.assertIsNone(self.press([])[0])

    def test_one_repeat_then_stop_until_the_user_retries_or_data_arrives(self):
        store = mock.Mock()
        allowed = []
        for _ in range(3):
            allowed.append(page_visit.may_check(self.task))
            page_visit.note(store, self.task, self.passed)
        self.assertEqual(allowed, [True, True, False])
        self.task.completed_bytes = 5000
        self.assertTrue(page_visit.may_check(self.task))
        self.task.completed_bytes = 0
        page_visit.reset(self.task)
        self.assertTrue(page_visit.may_check(self.task))
        self.assertEqual(self.task.browser_context, {"kept": 1})


class FileServer(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Length", "4")
        self.end_headers()
        self.wfile.write(b"PK\x03\x04"[:0 if self.command == "HEAD" else 4])

    do_HEAD = do_GET

    def log_message(self, *_args):
        pass


class WholeDownload(unittest.TestCase):
    def download(self, **followed):
        hops = [HopResult(1, LINK, GATE, "captcha_solved", captcha_encountered=True), HopResult(1, GATE, GATE, "page_needs_press")]
        chain = mock.AsyncMock(return_value=(GATE, hops))
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder, \
                mock.patch.object(RecursiveShortlinkResolver, "resolve_chain", chain), \
                mock.patch.object(solver_daemon, "follow_download_sync", return_value=followed):
            service = EngineService(folder)
            try:
                with mock.patch.object(service.plugins, "resolve", wraps=service.plugins.resolve) as tried:
                    task = service.dispatch("add_task", {"url": LINK, "destination": folder, "folder_path": folder})
                    service.dispatch("resume_engine")
                    deadline = time.monotonic() + 20
                    while (done := service.store.get(task["id"])).state not in {"completed", "failed", "needs_user"} and time.monotonic() < deadline:
                        time.sleep(0.05)
                    time.sleep(0.5)
                    return service.store.get(task["id"]), chain.await_count, tried.call_count
            finally:
                service.close()

    def test_a_page_that_does_not_open_asks_the_user_once_and_downloads_nothing(self):
        done, visits, tried = self.download(final_url=GATE, error="no buttons left")
        self.assertEqual((done.state, visits, tried, done.user_action), ("needs_user", 1, 0, "browser_handoff"), done.error)

    def test_the_file_behind_the_page_is_downloaded_and_the_original_link_kept(self):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FileServer)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        done, visits, _ = self.download(final_url=GATE, direct_url=f"http://127.0.0.1:{server.server_port}/film.zip")
        self.assertEqual((done.state, visits, done.source_url), ("completed", 1, LINK), done.error)


if __name__ == "__main__":
    unittest.main()

"""A check that was passed onto a dead server is a host that is down, not a CAPTCHA for the user."""
import functools
import tempfile
import unittest
from unittest import mock

from engine import server_down
from engine.browser_solver import solver_daemon
from engine.challenge_routing import Health
from engine.errors import NeedsCaptcha
from engine.models import DownloadTask
from engine.providers import cyberdrop_hosts
from engine.reliability import RetryPolicy
from engine.service import EngineService
from tests.chaos.helpers import set_direct_resolver, wait_until

URL = "https://files.example.test/file.bin"
MESSAGE = "The site's file server is not answering (error 521). Try again later."
CHECK = ("Just a moment...", 503, {"cf-mitigated": "challenge"})
DOWN = ("files.example.test | 521: Web server is down", 521, {})
NORMAL = ("Your file", 200, {})


class _Response:
    def __init__(self, frame, status, headers):
        self.url, self.status, self.headers, self.frame = URL, status, headers, frame
        self.request = self

    def is_navigation_request(self):
        return True


class _Page:
    """Shows each of `shown` (title, status, headers) in turn and stays on the last."""

    def __init__(self, shown):
        self.shown, self.now, self.listeners = list(shown), None, []
        self.url, self.main_frame, self.frames = URL, object(), []

    def on(self, event, listener):
        if event == "response":
            self.listeners.append(listener)

    def _show(self):
        self.now = self.shown.pop(0)
        for listener in self.listeners:
            listener(_Response(self.main_frame, *self.now[1:]))

    async def goto(self, *_args, **_kwargs):
        self._show()

    async def title(self):
        title = self.now[0]
        if self.shown:
            self._show()
        return title

    async def evaluate(self, script):
        return "UA" if script == "navigator.userAgent" else None

    async def content(self):
        return "<html></html>"

    async def query_selector(self, _selector):
        return None

    async def route(self, *_args):
        pass

    async def close(self):
        pass


class _Browser:
    def __init__(self, shown):
        self.shown = shown

    async def new_context(self, **_kwargs):
        return self

    async def new_page(self):
        return _Page(self.shown)

    async def cookies(self, *_args):
        return [{"name": "cf_clearance", "value": "c"}]

    async def add_cookies(self, _cookies):
        pass

    async def close(self):
        pass


class SolverVerdictTests(unittest.TestCase):
    def solve(self, shown, timeout=10.0):
        async def browser(_task_id=None):
            return _Browser(shown), "clearcote"

        with mock.patch.object(solver_daemon, "_ensure_browser", browser), \
                mock.patch.object(solver_daemon, "_wait_stagger", mock.AsyncMock()), \
                mock.patch("engine.browser_solver._ad_blocker", return_value=None), \
                mock.patch("engine.browser_solver.clearance_cache") as cache, \
                mock.patch("engine.media_hydrator.cache_solved_html"):
            return solver_daemon.solve_challenge_sync(URL, timeout), cache

    def test_a_passed_check_onto_a_521_page_is_a_server_error_and_keeps_its_clearance(self):
        result, cache = self.solve([CHECK, DOWN])
        self.assertEqual((result["success"], result["server_status"], result["error"]), (False, 521, MESSAGE))
        cache.set_clearance.assert_called_once()

    def test_any_5xx_answer_counts_whatever_the_title(self):
        self.assertEqual(self.solve([CHECK, ("Oops", 502, {})])[0]["server_status"], 502)

    def test_a_503_check_page_is_still_a_check(self):
        for shown in (CHECK, ("Just a moment...", 503, {}), ("One moment", 503, {"cf-mitigated": "challenge"})):
            with self.subTest(shown):
                self.assertNotIn("server_status", self.solve([shown], timeout=1.0)[0])

    def test_a_passed_check_onto_a_normal_page_succeeds_as_before(self):
        result, cache = self.solve([CHECK, NORMAL])
        self.assertTrue(result["success"])
        cache.set_clearance.assert_called_once()

    def test_the_title_only_counts_when_no_status_was_seen(self):
        document = server_down.MainDocument(mock.Mock())
        self.assertEqual(document.server_error(DOWN[0]), 521)
        self.assertIsNone(document.server_error("Error 521: what it means | a blog"))
        document.status = 200
        self.assertIsNone(document.server_error(DOWN[0]))


class DownloadOutcomeTests(unittest.TestCase):
    def run_task(self, url, **captcha):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        service = EngineService(folder.name)
        self.addCleanup(service.close)
        service.dispatch("ui_settings_update", {"settings": {"captcha": captcha}})

        def resolve(*_args, **_kwargs):
            raise NeedsCaptcha("Verify", "turnstile", {"page_url": url, "site_key": "k"})

        set_direct_resolver(service, resolve)
        down = {"success": False, "server_status": 521, "error": MESSAGE}
        for patcher in (mock.patch.object(solver_daemon, "solve_challenge_sync", side_effect=lambda *_a, **_k: dict(down)),
                        mock.patch("engine.captcha.AutomatedBrowserSolver.health", return_value=Health(True)),
                        mock.patch("engine.task_runner.RetryPolicy", functools.partial(RetryPolicy, base_delay_seconds=0))):
            patcher.start()
            self.addCleanup(patcher.stop)
        task = DownloadTask(url, folder.name, state="paused")
        service.store.save(task)
        service.dispatch("resume_task", {"id": task.id})
        wait_until(lambda: service.store.get(task.id).state == "failed", timeout=30, msg="the download did not fail")
        return service.store.get(task.id), [e["event_type"] for e in service.store.events_since()]

    def test_every_solving_path_ends_in_a_plain_failure(self):
        for name, url, captcha in (
                ("solver cascade", URL, {"captchaMaster": True, "captchaAutoSolve": False}),
                ("auto-solve alone", URL, {"captchaMaster": False, "captchaAutoSolve": True}),
                ("package part", "https://files.example.test/Set.part1.rar", {"captchaMaster": True, "captchaAutoSolve": True})):
            with self.subTest(name):
                task, events = self.run_task(url, **captcha)
                self.doCleanups()  # one engine at a time
                self.assertEqual(task.error, MESSAGE)
                self.assertEqual(task.stage_detail.get("failure_code"), "network")
                self.assertFalse(task.user_challenge)
                self.assertGreater(task.retry_count, 1)  # tried again first, like any host that is down
                self.assertNotIn("TaskNeedsUser", events)

    def test_a_provider_that_solves_for_itself_reports_the_host_as_down(self):
        with mock.patch.object(cyberdrop_hosts, "_fetch", return_value=(b"<div class='cf-turnstile'></div>", {}, URL)), \
                mock.patch.object(solver_daemon, "solve_challenge_sync", return_value={"success": False, "server_status": 521}), \
                self.assertRaises(server_down.SiteNotAnswering) as raised:
            cyberdrop_hosts.VikingfileProvider.resolve("https://vikingfile.com/f/abc", {})
        self.assertEqual((str(raised.exception), raised.exception.category), (MESSAGE, "provider_unavailable"))


if __name__ == "__main__":
    unittest.main()

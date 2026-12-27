"""The saved task says whose turn a CAPTCHA is, with no gap in which the user is asked for nothing."""
import tempfile
import unittest
from unittest import mock

from engine.browser_solver import solver_daemon
from engine.challenge_routing import Health
from engine.errors import NeedsCaptcha
from engine.models import DownloadTask
from engine.service import EngineService
from tests.chaos.helpers import set_direct_resolver, wait_until

URL = "https://fixture.invalid/file.bin"
SOLVED = {"success": True, "turnstile_token": "tok", "cookies": {}, "engine": "clearcote"}
FAILED = {"success": False, "error": "no"}


class CaptchaTurnTests(unittest.TestCase):
    def run_task(self, *, url: str = URL, answer: dict = SOLVED, healthy: bool = True, **captcha) -> tuple[list, list, DownloadTask]:
        """Every (solver_active, verifying) saved while the task waited, the events, and the final task."""
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        # Register solver patches BEFORE EngineService so LIFO cleanup closes the
        # service and drains workers while solve_challenge_sync is still mocked.
        for patcher in (mock.patch.object(solver_daemon, "solve_challenge_sync", side_effect=lambda *_a, **_k: dict(answer)),
                        mock.patch("engine.captcha.AutomatedBrowserSolver.health", return_value=Health(healthy))):
            patcher.start()
            self.addCleanup(patcher.stop)
        service = EngineService(folder.name)
        self.addCleanup(service.close)
        service.dispatch("ui_settings_update", {"settings": {"captcha": captcha}})
        tries: list[int] = []

        def resolve(_url, *_args, **_kwargs):
            tries.append(1)
            if len(tries) > 1:
                raise ValueError("the answer reached the site")
            raise NeedsCaptcha("Verify", "turnstile", {"page_url": url, "site_key": "k"})

        set_direct_resolver(service, resolve)
        saved: list[tuple] = []
        for name in ("save", "save_with_event"):
            original = getattr(service.store, name)

            def record(task, *args, _original=original, **kwargs):
                if getattr(task, "state", None) == "needs_user":
                    told = task.user_challenge or {}
                    saved.append((told.get("solver_active"), bool(told.get("verifying"))))
                return _original(task, *args, **kwargs)

            patcher = mock.patch.object(service.store, name, side_effect=record)
            patcher.start()
            self.addCleanup(patcher.stop)
        task = DownloadTask(url, folder.name, state="paused")
        service.store.save(task)
        service.dispatch("resume_task", {"id": task.id})
        given_up = lambda: (service.store.get(task.id).user_challenge or {}).get("solver_active") is False
        wait_until(lambda: len(tries) > 1 or given_up(), msg="neither answered nor given to the user")
        if len(tries) <= 1:
            wait_until(lambda: any(e["event_type"] == "TaskNeedsUser" for e in service.store.events_since()), msg="the user was not told")
        return saved, [e["event_type"] for e in service.store.events_since()], service.store.get(task.id)

    def assert_the_apps_turn(self, saved, events):
        self.assertTrue(saved)
        self.assertTrue(all(active or verifying for active, verifying in saved), saved)
        self.assertNotIn("TaskNeedsUser", events)
        self.assertNotIn("CaptchaChallengeRequired", events)

    def test_a_check_the_app_solves_never_becomes_the_users(self):
        for name, captcha in (("solver cascade", {"captchaMaster": True, "captchaAutoSolve": False}),
                              ("auto-solve alone", {"captchaMaster": False, "captchaAutoSolve": True})):
            with self.subTest(name):
                self.assert_the_apps_turn(*self.run_task(**captcha)[:2])

    def test_a_package_part_never_becomes_the_users_either(self):
        self.assert_the_apps_turn(*self.run_task(url="https://fixture.invalid/Game.part1.rar", captchaMaster=True, captchaAutoSolve=True)[:2])

    def test_with_solving_off_the_user_is_asked_at_once(self):
        saved, events, _ = self.run_task(captchaMaster=False, captchaAutoSolve=False)
        self.assertEqual({active for active, _ in saved}, {False})
        self.assertIn("TaskNeedsUser", events)

    def test_without_a_browser_the_user_is_asked_at_once(self):
        saved, _, _ = self.run_task(healthy=False, captchaMaster=True, captchaAutoSolve=True)
        self.assertEqual({active for active, _ in saved}, {False})

    def test_the_user_is_asked_once_every_attempt_has_failed(self):
        for name, captcha in (("cascade only", {"captchaMaster": True, "captchaAutoSolve": False}),
                              ("cascade and second attempt", {"captchaMaster": True, "captchaAutoSolve": True})):
            with self.subTest(name):
                saved, events, task = self.run_task(answer=FAILED, **captcha)
                turns = [active for active, _ in saved]
                self.assertTrue(turns[0])
                self.assertEqual(turns, sorted(turns, reverse=True), "it went back and forth")
                self.assertEqual((turns[-1], events.count("TaskNeedsUser"), task.state), (False, 1, "needs_user"))


if __name__ == "__main__":
    unittest.main()

"""Pausing, canceling or deleting a download ends its CAPTCHA work; only Resume starts it again."""
import asyncio
import tempfile
import threading
import time
import unittest
from unittest import mock

from engine.challenge_routing import Health
from engine.browser_solver import BrowserSolverDaemon, solver_daemon
from engine.errors import NeedsCaptcha
from engine.models import DownloadTask
from engine.service import EngineService
from engine.telemetry import telemetry_bus
from tests.chaos.helpers import set_direct_resolver, wait_task_states, wait_until

URL = "https://fixture.invalid/file.bin"
ANSWER = {"success": True, "turnstile_token": "tok", "cookies": {"cf_clearance": "cf"}, "engine": "clearcote"}


class StoppedCaptchaTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = folder.name
        self.addCleanup(folder.cleanup)
        self.resolves: list[bool] = []
        self.solves: list[str] = []
        self.solving, self.answer = threading.Event(), threading.Event()

        def resolve(_url, *_args, **_kwargs):
            self.resolves.append(True)
            raise NeedsCaptcha("Verify", "turnstile", {"page_url": URL, "site_key": "k"})

        def solve(_url, _timeout, _cookies, task_id, **_kwargs):
            self.solves.append(task_id)
            self.solving.set()
            self.answer.wait(20)
            return dict(ANSWER)

        # Register solver patches BEFORE EngineService so LIFO cleanup closes the
        # service and drains workers while solve_challenge_sync is still mocked.
        for patch in (mock.patch.object(solver_daemon, "solve_challenge_sync", side_effect=solve),
                      mock.patch("engine.captcha.AutomatedBrowserSolver.health", return_value=Health(True))):
            patch.start()
            self.addCleanup(patch.stop)

        self.service = EngineService(self.root)
        self.addCleanup(self.service.close)
        self.addCleanup(self.answer.set)
        self.service.dispatch("ui_settings_update", {"settings": {"captcha": {
            "captchaMaster": True, "captchaAutoSolve": True}}})
        set_direct_resolver(self.service, resolve)

    def start(self) -> str:
        task = DownloadTask(URL, self.root, state="paused")
        self.service.store.save(task)
        self.service.dispatch("resume_task", {"id": task.id})
        self.assertTrue(self.solving.wait(15), "no solver started")
        wait_task_states(self.service, task.id, {"needs_user"})
        return task.id

    def stop_and_answer(self, stop) -> tuple[DownloadTask | None, list[str]]:
        """Stop the download mid-solve, then let the browser hand over a good answer."""
        messages: list[str] = []
        record = telemetry_bus.record

        def capture(**kwargs):
            messages.append(str(kwargs.get("message")))
            return record(**kwargs)

        with mock.patch.object(telemetry_bus, "record", side_effect=capture):
            task_id = self.start()
            stop(task_id)
            self.answer.set()
            wait_until(lambda: any("[CAPTCHA_ANSWER_DROPPED]" in m for m in messages), msg="the answer was not dropped")
            time.sleep(0.7)
        self.assertEqual((len(self.solves), len(self.resolves)), (1, 1), "the download or a solver started again")
        self.assertFalse([m for m in messages if "[CAPTCHA_AUTOSOLVE]" in m or "[CAPTCHA_WAITING_USER]" in m])
        return self.service.store.get(task_id), messages

    def test_pause(self):
        task, _ = self.stop_and_answer(lambda i: self.service.dispatch("pause_task", {"id": i}))
        self.assertEqual((task.state, task.paused_reason), ("paused", "Paused by user"))

    def test_a_pause_by_the_engine_keeps_its_reason(self):
        task, _ = self.stop_and_answer(lambda i: self.service.dispatch("pause_task", {"id": i, "reason": "VPN is off"}))
        self.assertEqual((task.state, task.paused_reason), ("paused", "VPN is off"))

    def test_pause_all(self):
        task, _ = self.stop_and_answer(lambda _i: self.service.dispatch("tasks_pause_all", {}))
        self.assertEqual((task.state, task.paused_reason), ("paused", "Paused by global control"))

    def test_cancel_stop_all_and_delete(self):
        for stop, state in (("cancel_task", "canceled"), ("tasks_stop_all", "canceled"), ("delete_task", None)):
            with self.subTest(stop):
                for seen in (self.solves, self.resolves):
                    seen.clear()
                self.solving.clear()
                self.answer.clear()
                task, _ = self.stop_and_answer(lambda i: self.service.dispatch(stop, {"id": i}))
                self.assertEqual(getattr(task, "state", None), state)

    def test_an_answer_on_a_running_download_still_continues_it(self):
        self.start()
        self.answer.set()
        wait_until(lambda: len(self.resolves) >= 2, msg="the solved download did not continue")

    def test_an_answer_typed_by_the_user_still_works(self):
        self.answer.set()
        with mock.patch.object(self.service, "_captcha_auto_solve_enabled", return_value=False), \
                mock.patch.object(solver_daemon, "solve_challenge_sync", side_effect=lambda *_a, **_k: (
                    self.solving.set(), {"success": False, "error": "no"})[1]):
            task_id = self.start()
            waiting = lambda: [c for c in self.service.captcha.list_pending_challenges(task_id)
                               if c["params"].get("coordinator_state") == "manual_required"]
            challenge = wait_until(waiting)[0]
            answer = self.service.dispatch("captcha_solve", {"challenge_id": challenge["id"], "solution": {"token": "typed"}})
            self.assertTrue(answer["success"])
            wait_until(lambda: len(self.resolves) >= 2, msg="the typed answer did not continue the download")

    def test_a_paused_download_takes_no_answer(self):
        task = DownloadTask(URL, self.root, state="paused")
        self.service.store.save(task)
        from engine.captcha import CaptchaChallenge
        self.service.captcha.register_challenge(CaptchaChallenge(id="old", task_id=task.id, params={"page_url": URL}))
        answer = self.service.dispatch("captcha_solve", {"challenge_id": "old", "solution": {"token": "late"}})
        self.assertEqual(answer.get("outcome"), "closed")
        self.assertEqual(self.service.store.get(task.id).state, "paused")


class BrowserCancelTests(unittest.TestCase):
    def test_cancelling_a_download_ends_its_browser_work_at_once(self):
        daemon = BrowserSolverDaemon()
        self.addCleanup(daemon.close)
        started, closed, results = threading.Event(), threading.Event(), []

        async def work(*_args):
            started.set()
            try:
                await asyncio.sleep(30)
            finally:
                closed.set()

        daemon._execute_solve_on_actor = work
        solve = threading.Thread(target=lambda: results.append(daemon.solve_challenge_sync(URL, 30, None, "t1")))
        solve.start()
        self.assertTrue(started.wait(10))
        # The work can start before the waiting thread has recorded it; the engine covers that with its stopped callback.
        wait_until(lambda: daemon._jobs.get("t1"), msg="the browser work was never recorded")
        self.assertEqual((daemon.cancel_task("other"), daemon.cancel_task("t1")), (0, 1))
        solve.join(5)
        self.assertTrue(closed.wait(5), "the page was left open")
        self.assertTrue(results and results[0]["cancelled"])
        self.assertEqual(daemon._active_solves, 0)
        daemon.set_stopped_callback(lambda _task: "download paused")
        self.assertTrue(daemon.solve_challenge_sync(URL, 30, None, "t1")["cancelled"])


if __name__ == "__main__":
    unittest.main()

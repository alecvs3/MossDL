"""Browser startup and progress regressions, without opening a site."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from engine.activity_history import captcha_history_entry
from engine.browser_solver import BrowserSolverDaemon
from engine.captcha import AutomatedBrowserSolver
from engine.explore_captcha import report_verification


class BrowserStartupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.daemon = BrowserSolverDaemon()
        self.stages = []
        self.daemon.set_stage_callback(lambda task, step, data: self.stages.append((task, step, data)))

    async def test_concurrent_cold_start_and_disconnected_relaunch(self):
        entered = asyncio.Event()
        release = asyncio.Event()
        browser = Mock()

        async def launch(**kwargs):
            entered.set()
            await release.wait()
            return browser

        driver = self.daemon._pw = Mock()
        driver.chromium.launch = AsyncMock(side_effect=launch)
        with patch("engine.browser_solver.get_clearcote_executable", return_value=Mock()):
            first = asyncio.create_task(self.daemon._ensure_browser("first"))
            await asyncio.wait_for(entered.wait(), 2)
            second = asyncio.create_task(self.daemon._ensure_browser("second"))
            asyncio.get_running_loop().call_soon(release.set)
            results = await asyncio.gather(first, second)
            self.assertEqual(results, [(browser, "clearcote")] * 2)
            driver.chromium.launch.assert_awaited_once()
            self.assertEqual([s[1] for s in self.stages], ["browser_start", "browser_wait", "browser_reuse"])
            browser.is_connected.return_value = False
            await self.daemon._ensure_browser("third")
            self.assertEqual(driver.chromium.launch.await_count, 2)

    async def test_fallback_reuses_camoufox_without_retrying_broken_driver(self):
        camoufox = Mock()
        self.daemon._camoufox_browser = camoufox
        with patch("engine.browser_solver.get_clearcote_executable", return_value=Mock()), \
             patch.object(self.daemon, "_ensure_chromium_driver", side_effect=ImportError) as driver:
            for i in range(2):
                self.assertEqual(await self.daemon._ensure_browser(str(i)), (camoufox, "camoufox"))
            driver.assert_awaited_once()
        self.assertIn(("0", "browser_fallback", {"engine": "camoufox"}), self.stages)

    async def test_camoufox_only_needs_no_chromium_driver(self):
        self.daemon._camoufox_browser = Mock()
        with patch("engine.browser_solver.get_clearcote_executable", return_value=None), \
             patch.object(self.daemon, "_ensure_chromium_driver") as driver:
            self.assertEqual((await self.daemon._ensure_browser())[1], "camoufox")
            driver.assert_not_called()
        with patch("engine.clearcote_manager.get_clearcote_executable", return_value=None), \
             patch("engine.camoufox_manager.get_camoufox_executable", return_value=Mock()):
            self.assertTrue(AutomatedBrowserSolver().health().healthy)

    async def test_explore_worker_events_are_scoped_and_redacted(self):
        service = SimpleNamespace(_loop=asyncio.get_running_loop(), events=Mock())

        def execute(*args):
            self.daemon._notify_stage(None, "browser_context", {"engine": "camoufox"})
            self.daemon._notify_stage(None, "primed", {"direct_url": "private"})
            return {"success": True}

        try:
            with patch.object(self.daemon, "_execute_solve_on_actor", side_effect=execute):
                with report_verification(service, "request-1"):
                    await asyncio.to_thread(self.daemon.solve_challenge_sync, "https://fixture.invalid")
                await asyncio.to_thread(self.daemon.solve_challenge_sync, "https://fixture.invalid")
            payloads = [c.args[2] for c in service.events.emit.call_args_list]
            self.assertEqual([p["step"] for p in payloads], ["solver_queued", "browser_context", "primed"])
            self.assertEqual(payloads[-1], {"request_id": "request-1", "step": "primed", "engine": "Camoufox"})
        finally:
            await asyncio.to_thread(self.daemon.close)

    def test_history_keeps_solver_id_and_reports_actual_engine(self):
        history = captcha_history_entry({"id": "1", "solver_id": "automated_browser",
                                         "params": {"browser_engine": "camoufox"}})
        self.assertEqual(history["solver_id"], "automated_browser")
        self.assertEqual(history["solver_label"], "Camoufox")

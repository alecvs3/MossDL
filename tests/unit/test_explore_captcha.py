import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call, patch

from engine.captcha import AutomatedBrowserSolver, CaptchaType, Health
from engine.explore_auth import ExploreAuth
from engine.explore_captcha import run_with_verification
from engine.shortlink_resolver import RecursiveShortlinkResolver


class ExploreCaptchaTests(unittest.TestCase):
    url = "https://source.example/page"
    gate = {"gated": True, "gate_type": "captcha_gate"}

    def setUp(self):
        self.prefs = {"captchaMaster": True, "captchaAutoSolve": True}
        self.solver = AutomatedBrowserSolver()
        self.solver.health = Mock(return_value=Health(True))
        self.solver.solve = AsyncMock(return_value={"cookies": {"clearance": "verified"}})
        self.manager = SimpleNamespace(solvers=[self.solver], host_skipped=Mock(return_value=False))
        self.service = SimpleNamespace(captcha=self.manager, _ui_settings=lambda: {"captcha": self.prefs})
        self.auth = ExploreAuth(cookies="login=secret")

    def attempt(self, *results):
        self.action = Mock(side_effect=results)
        return run_with_verification(self.service, self.url, self.auth, self.action)

    def test_existing_opt_in_retries_once_even_if_still_gated(self):
        second = {"gate_type": "verification_gate"}
        self.assertIs(self.attempt(self.gate, second), second)
        self.assertEqual(self.action.call_args_list, [call(""), call(self.url)])
        self.solver.solve.assert_awaited_once()
        challenge = self.solver.solve.await_args.args[0]
        self.assertEqual(challenge.captcha_type, CaptchaType.BROWSER_SESSION)
        self.assertEqual(challenge.params["cookies"]["login"], "secret")

    def test_each_switch_can_disable_explore(self):
        for key in ("captchaMaster", "captchaAutoSolve", "captchaAutoSolveExplore"):
            with self.subTest(key=key), patch.dict(self.prefs, {key: False}):
                self.assertIs(self.attempt(self.gate), self.gate)
        self.solver.solve.assert_not_called()

    def test_a_search_solves_three_sites_once_each_and_no_more(self):
        from engine.explore_request import SolveBudget
        budget, solved = SolveBudget(), []
        for host in ("a", "a", "b", "c", "d"):
            url = f"https://{host}.test/file"
            action = Mock(side_effect=[self.gate, {"gated": False}])
            result = run_with_verification(self.service, url, ExploreAuth(), action, budget)
            solved.append(not result["gated"])
        self.assertEqual(solved, [True, False, True, True, False])

    def test_a_solver_that_is_off_uses_none_of_the_budget(self):
        from engine.explore_request import SolveBudget
        self.prefs["captchaAutoSolve"] = False
        budget = SolveBudget()
        run_with_verification(self.service, self.url, ExploreAuth(), Mock(return_value=self.gate), budget)
        self.assertEqual(budget.hosts, set())

    def test_host_skip_and_non_captcha_pages(self):
        for kind in (None, "login_gate", "countdown_gate", "monetized_ad_gate"):
            result = {"gate_type": kind}
            self.assertIs(self.attempt(result), result)
        self.manager.host_skipped.return_value = True
        self.assertIs(self.attempt(self.gate), self.gate)
        self.solver.solve.assert_not_called()

    def test_failure_keeps_manual_fallback(self):
        self.solver.solve.side_effect = [RuntimeError("offline"), None, {"token": "not a session"}]
        for _ in range(3):
            self.assertIs(self.attempt(self.gate), self.gate)
            self.action.assert_called_once_with("")
        self.assertEqual(self.solver.solve.await_count, 3)

    def test_solved_without_cookies_or_direct_url_keeps_manual_fallback_and_logs_flags(self):
        self.solver.solve = AsyncMock(return_value={
            "success": True,
            "cookies": {},
            "turnstile_token": "tok_example",
            "direct_url": "",
        })
        recorded = []
        with patch("engine.explore_captcha.telemetry_bus.record", side_effect=lambda **kw: recorded.append(kw)):
            self.assertIs(self.attempt(self.gate), self.gate)
        self.action.assert_called_once_with("")
        msg_ctx = next(r["context"] for r in recorded if "No reusable browser session" in r["message"])
        self.assertEqual(msg_ctx["success"], True)
        self.assertEqual(msg_ctx["has_cookies"], False)
        self.assertEqual(msg_ctx["has_direct_url"], False)
        self.assertEqual(msg_ctx["has_turnstile_token"], True)

    def test_follow_redirect_keeps_login_separate(self):
        target = "https://other.example/check"
        result = {"captcha": True, "final_url": target}
        self.assertEqual(self.attempt(result, {"captcha": False}), {"captcha": False})
        self.assertEqual(self.action.call_args_list, [call(""), call(target)])
        self.assertEqual(self.solver.solve.await_args.args[0].params["cookies"], {})
        session = SimpleNamespace(cookies={"clearance": "verified"})
        with patch("engine.explore_auth.clearance_cache.get_clearance",
                   side_effect=lambda url: session if url == target else None):
            records = self.auth.playwright_cookies(self.url, verified_url=target)
        self.assertEqual({c["name"]: c["domain"] for c in records},
                         {"login": "source.example", "clearance": "other.example"})

    def test_shortlink_opt_out_stops_before_automatic_solvers(self):
        manager = Mock()
        resolver = RecursiveShortlinkResolver(captcha_manager=manager)
        body = '<div class="g-recaptcha" data-sitekey="example"></div>'
        with patch.object(resolver, "_fetch", return_value=(200, "text/html", {}, body, self.url)):
            _, hops = asyncio.run(resolver.resolve_chain(self.url, allow_captcha=False))
        self.assertEqual(hops[-1].strategy, "captcha_failed")
        manager.request_solution.assert_not_called()

    def test_service_persists_opt_out_across_parent_toggles(self):
        from tempfile import TemporaryDirectory
        from engine.service import EngineService

        with TemporaryDirectory(ignore_cleanup_errors=True) as directory:
            service = EngineService(directory)
            try:
                def update(**prefs):
                    service.dispatch("ui_settings_update", {"settings": {"captcha": prefs}})

                update(captchaMaster=True, captchaAutoSolve=True)
                service.captcha.solvers = [self.solver]
                with patch("engine.explore_orchestrator.orchestrate_explore",
                           side_effect=[self.gate, {"gated": False}, self.gate]) as crawl:
                    self.assertFalse(service.dispatch("crawl_page_matrix", {"url": self.url})["gated"])
                    self.assertEqual(crawl.call_args.kwargs["verified_url"], self.url)
                    update(captchaAutoSolveExplore=False)
                    update(captchaAutoSolve=False)
                    update(captchaAutoSolve=True)
                    self.assertTrue(service.dispatch("crawl_page_matrix", {"url": self.url})["gated"])
                    self.solver.solve.assert_awaited_once()
            finally:
                service.close()

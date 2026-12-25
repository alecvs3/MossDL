import os
import unittest
from unittest.mock import AsyncMock, Mock, patch

from benchmark.explore_corpus.v5_gates import CaptureGates

from benchmark.explore_corpus.v5_clearcote_harness import AdversarialFixtureServer

from benchmark.explore_corpus.v5_agent_harness import capture_url_clearcote, classify_follow_terminal, inspect_url_clearcote, step_click_clearcote
from engine.button_follower import FollowResult


class GateClassification(unittest.TestCase):
    def test_fixture_reselects_browser_blocked_port(self):
        blocked = Mock(server_port=6697)
        from http.server import ThreadingHTTPServer
        with patch("benchmark.explore_corpus.v5_clearcote_harness.ThreadingHTTPServer",
                   side_effect=[blocked, ThreadingHTTPServer(("127.0.0.1", 0), Mock())]):
            with AdversarialFixtureServer() as server:
                self.assertIsNot(server._httpd, blocked)
        blocked.server_close.assert_called_once()

    def test_non_captcha_gates(self):
        for outcome, status in (("login_gate", "login_gate"), ("monetized_ad_gate", "blocked_gate"),
                                ("redirect_to_gate", "blocked_gate"), ("verification_gate", "captcha_gate")):
            result = FollowResult(start_url="https://example.org", outcome=outcome, gated=True)
            self.assertEqual(classify_follow_terminal(result)[0], status)


class NavigationChecks(unittest.IsolatedAsyncioTestCase):
    async def test_countdown_snapshot_uses_capture_script(self):
        from engine.button_follower import _wait_countdown
        rows = [{"context_v1": {"present": True}}]
        page = Mock(evaluate=AsyncMock(side_effect=["Please wait 10 seconds", rows]))
        observe = Mock()
        await _wait_countdown(page, candidate_script="capture", on_wait_start=observe, max_wait=0)
        page.evaluate.assert_any_await("capture")
        observe.assert_called_once_with(rows, "countdown")

    async def test_recheck_redirect_after_challenge(self):
        from patchright.async_api import Error
        page = Mock(url="https://example.test/", frames=[], wait_for_load_state=AsyncMock())
        page.evaluate = AsyncMock(side_effect=[
            ["Just a moment...", "", "", False],
            Error("Page.evaluate: Execution context was destroyed, most likely because of a navigation."),
            ["Payment required", "", "", False],
        ])
        gates = CaptureGates(2000)
        self.assertEqual(await gates(page), "payment_gate")
        self.assertEqual(gates.events, ["verification_started", "gate_navigation_retry", "verification_blocked"])

    async def test_other_failures_and_redirect_loop_propagate(self):
        from patchright.async_api import Error
        for message, count in (("Target closed", 1), ("Execution context was destroyed", 4)):
            page = Mock(url="https://example.test/", wait_for_load_state=AsyncMock(),
                        evaluate=AsyncMock(side_effect=Error(message)))
            with self.assertRaises(Error):
                await CaptureGates(1000)(page)
            self.assertEqual(page.evaluate.await_count, count)


@unittest.skipUnless(os.getenv("MOSSDL_TEST_CLEARCOTE_V5") == "1", "requires Clearcote")
class BrowserGates(unittest.IsolatedAsyncioTestCase):
    async def capture(self, body, budget=2000):
        with AdversarialFixtureServer() as server, patch("engine.browser_solver._TURNSTILE_HOST", "127.0.0.1"):
            server.pages["/start"] = body.replace("/file.zip", next(iter(server.payloads)))
            server.pages["/widget"] = """<input type=checkbox onclick="parent.postMessage('done','*')">"""
            return await capture_url_clearcote(server.url_for("/start"), split="development", verification_ms=budget)

    async def test_follow_after_checkbox(self):
        record = await self.capture("""<script>
            onmessage = () => document.body.innerHTML = '<a href="/file.zip">Download file</a>'
            </script><div class="cf-turnstile">Verify</div><iframe src="/widget"></iframe>""")
        terminal = record["terminal"]
        self.assertEqual(terminal["status"], "observed_download", terminal)
        self.assertIn("checkbox_clicked", terminal["route_summary"]["notes"])
        self.assertIn("verification_cleared", terminal["route_summary"]["notes"])

    async def test_persistent_verification(self):
        terminal = (await self.capture("<title>Just a moment...</title>", 350))["terminal"]
        self.assertEqual(terminal["status"], "captcha_gate")
        self.assertIn("verification_timeout", terminal["route_summary"]["notes"])

    async def test_required_gates_take_priority(self):
        for message, expected in (("Sign in to access this download", "login_gate"),
                                  ("Subscription required", "blocked_gate")):
            record = await self.capture(f"<h1>{message}</h1><a href='/file.zip'>Download</a>"
                                        "<div class='cf-turnstile'>Verify</div>")
            self.assertEqual(record["terminal"]["status"], expected)
            self.assertEqual(record["hops"], [])

    async def test_explicit_path_stops_at_payment(self):
        with AdversarialFixtureServer() as server:
            server.pages["/start"] = '<a href="/pay">Continue</a>'
            server.pages["/pay"] = '<h1>Payment required</h1><button>Pay</button>'
            inspection = await inspect_url_clearcote(server.url_for("/pay"), wait_after_load_ms=0)
            self.assertEqual(inspection["gate"], "payment_gate")
            self.assertEqual(inspection["candidates"], [])
            record = await step_click_clearcote(server.url_for("/start"), [0, 0], settle_ms=300)
            self.assertEqual(record["terminal"]["status"], "blocked_gate")
            self.assertEqual(len(record["hops"]), 1)

    async def test_live_selector_rechecks_disclosure_and_control(self):
        with AdversarialFixtureServer() as server:
            server.pages["/start"] = """<details><summary>Versions</summary>
                <a href="/next">Release</a></details>"""
            server.pages["/next"] = """<li data-toggle="episodes">Episodes</li>
                <div class="opener">Mirrors</div>"""
            seen = []
            observations = []

            def choose(step, url, candidates):
                visible = [c for c in candidates if c["visible"]]
                seen.append([c["text"] for c in visible])
                return visible[-1]["index"] if step < 2 else None

            record = await step_click_clearcote(
                server.url_for("/start"), [], choose=choose, settle_ms=250, split="development",
                ready_selector="summary", extra_selector=".opener",
                observe_page=lambda i, url, text: observations.append(text))
            self.assertNotIn("Release", observations[0])
            self.assertIn("Release", observations[1])
            self.assertEqual(seen, [["Versions"], ["Versions", "Release"], ["Episodes", "Mirrors"]])
            self.assertEqual([h["action"] for h in record["hops"]], ["click", "click", "stop"])
            self.assertTrue(all("network_v1" in h for h in record["hops"]))

    async def test_live_selector_refuses_changed_target(self):
        with AdversarialFixtureServer() as server:
            server.pages["/start"] = """<a href="/wrong">Target</a><script>
                const a = document.querySelector('a');
                new MutationObserver(() => a.textContent = 'Unrelated')
                    .observe(a, {attributes:true, attributeFilter:['data-tm-candidate']});
                </script>"""
            record = await step_click_clearcote(server.url_for("/start"), [], choose=lambda *_: 0,
                                                settle_ms=100, split="development")
            self.assertEqual(record["hops"][0]["outcome"], "candidate_changed")
            self.assertIsNone(record["hops"][0]["chosen_index"])
            self.assertNotIn("/wrong", [r["path"] for r in server.request_log])

    async def test_live_selector_switches_to_matching_popup(self):
        with AdversarialFixtureServer() as server:
            server.pages["/start"] = """<a href="/next" onclick="window.open(this.href);return false">Go</a>"""
            server.pages["/next"] = "<h1>Subscription required</h1>"
            record = await step_click_clearcote(server.url_for("/start"), [], choose=lambda *_: 0,
                                                max_steps=2, follow_popup=True, settle_ms=600, split="development")
            self.assertEqual(record["terminal"]["status"], "blocked_gate")
            self.assertEqual(len(record["hops"]), 1)

    async def test_live_selector_budget_is_not_an_empty_route(self):
        with AdversarialFixtureServer() as server:
            server.pages["/start"] = "<button>Show more</button>"
            record = await step_click_clearcote(server.url_for("/start"), [], choose=lambda *_: 0,
                                                max_steps=1, settle_ms=0, split="development")
            self.assertEqual(record["terminal"]["status"], "budget_exhausted")

    async def test_session_verifier_runs_before_context_cleanup(self):
        import hashlib
        with AdversarialFixtureServer() as server:
            spec = next(iter(server.payloads.values()))
            server.pages["/start"] = f'<a href="{spec.route_path}?key=private">Download</a>'

            async def verify(result, context, page):
                self.assertIn(page, context.pages)
                self.assertEqual(result.direct_url, server.url_for(spec.route_path) + "?key=private")
                response = await context.request.get(result.direct_url)
                data = await response.body()
                digest = hashlib.sha256(data).hexdigest()
                return dict(verified=digest == spec.sha256, sha256=digest, size_bytes=len(data))

            record = await step_click_clearcote(server.url_for("/start"), [0], session_verifier=verify,
                                                settle_ms=500, split="development")
            self.assertEqual(record["terminal"]["status"], "verified_download")
            self.assertNotIn("key=private", str(record))

    async def test_visible_image_prompt_and_waiting_page(self):
        for body in (
            '<img id="captchaImage" width=100 height=60> If entered incorrectly, the captcha will automatically reload.',
            '<title>One moment, please...</title>Please wait while your request is being verified...',
        ):
            result = await self.capture(body, budget=0)
            self.assertEqual(result["terminal"]["status"], "captcha_gate")
            self.assertEqual(result["hops"], [])

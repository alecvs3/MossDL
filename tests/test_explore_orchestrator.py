"""Fast offline unit tests for Explore orchestrator, followable qualification, and auth."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from engine.dom_cleaner import DomCleaner
from engine.element_scorer import ElementScorer, qualify_followable
from engine.explore_auth import ExploreAuth, resolve_effective_auth
from engine.explore_orchestrator import detect_access_gate, detect_bot_protection, orchestrate_explore, strip_tracking_params
from engine.host_capability import host_capability_cache
from engine.models import ResolvedItem


class _FakeHTTPResponse:
    def __init__(self, body: str, status: int = 200, headers: dict[str, str] | None = None):
        self._body = body.encode("utf-8")
        self.status = status
        self.headers = headers or {"Content-Type": "text/html; charset=utf-8"}

    def read(self, _limit: int = -1) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestFollowableQualification(unittest.TestCase):
    def test_schemes_and_buttons(self) -> None:
        self.assertEqual(qualify_followable("a", "https://example.com/file"), (True, None))
        self.assertEqual(qualify_followable("a", "http://example.com/page"), (True, None))
        self.assertEqual(qualify_followable("button", "")[0], True)
        self.assertEqual(qualify_followable("form", "")[0], True)

        for bad in ("javascript:void(0)", "JAVASCRIPT:alert(1)", "mailto:a@b.com", "tel:+12345", "data:text/plain,hi", ""):
            ok, reason = qualify_followable("a", bad)
            self.assertFalse(ok, f"Expected unfollowable for {bad!r}")
            self.assertTrue(reason)

        ok, reason = qualify_followable("a", "https://example.com/post#comments", source_url="https://example.com/post")
        self.assertFalse(ok)
        self.assertIn("current page", reason or "")


class TestBotProtectionDetection(unittest.TestCase):
    def test_cloudflare_and_spa_signals(self) -> None:
        cf_html = "<html><title>Just a moment...</title><body><div class='cf-turnstile'></div></body></html>"
        cleaner = DomCleaner(base_url="https://protected.example")
        cleaner.feed(cf_html)
        signals = detect_bot_protection(403, {"cf-mitigated": "challenge"}, cf_html, cleaner)
        self.assertIn("http_403", signals)
        self.assertIn("cf_mitigated_header", signals)
        self.assertIn("cloudflare_challenge", signals)

        spa_html = '<html><body><div id="root"></div><script src="/app.js"></script></body></html>'
        spa_cleaner = DomCleaner(base_url="https://spa.example")
        spa_cleaner.feed(spa_html)
        spa_signals = detect_bot_protection(200, {}, spa_html, spa_cleaner)
        self.assertIn("spa_empty_shell", spa_signals)

        clean_html = '<html><body><a href="https://cdn.example/archive.zip">Download archive.zip (42 MB)</a></body></html>'
        clean_cleaner = DomCleaner(base_url="https://clean.example")
        clean_cleaner.feed(clean_html)
        self.assertEqual(detect_bot_protection(200, {}, clean_html, clean_cleaner), [])


class TestExploreOrchestrator(unittest.TestCase):
    def setUp(self) -> None:
        host_capability_cache.clear()

    def test_tier0_plugin_fast_path(self) -> None:
        plugins = MagicMock()
        plugins.provider_for.return_value = "gofile"
        plugins.resolve.return_value = [
            ResolvedItem(provider="gofile", source_url="https://gofile.io/d/abc", direct_url="https://srv.gofile.io/f.zip", display_name="pack.zip", size=1048576)
        ]
        res = orchestrate_explore("https://gofile.io/d/abc", plugins=plugins)
        self.assertEqual(res["tier_used"], "plugin:gofile")
        self.assertEqual(res["total_elements"], 1)
        self.assertEqual(res["elements"][0]["filename_hint"], "pack.zip")
        self.assertFalse(res["terminal"])

    def test_tier1_media_extractor_fast_path(self) -> None:
        media = MagicMock()
        media.available = True
        media.can_handle.return_value = True
        media.extract.return_value = {
            "title": "Sample Video",
            "resolved_item": ResolvedItem(provider="media", source_url="https://youtu.be/xyz", direct_url="https://cdn/v.mp4", display_name="Sample Video.mp4", metadata={"extractor": "youtube"}),
            "formats": [
                {"format_id": "22", "ext": "mp4", "url": "https://cdn/720.mp4", "height": 720, "resolution": "720p", "filesize": 5_000_000, "is_video": True, "is_audio": True, "protocol": "https"},
                {"format_id": "140", "ext": "m4a", "url": "https://cdn/audio.m4a", "height": None, "resolution": "audio only", "filesize": 1_000_000, "is_video": False, "is_audio": True, "protocol": "https"},
            ],
        }
        res = orchestrate_explore("https://youtu.be/xyz", media_extractor=media)
        self.assertEqual(res["tier_used"], "media")
        self.assertEqual(res["total_elements"], 2)
        self.assertEqual(res["elements"][0]["format_id"], "22")
        self.assertFalse(res["elements"][0]["followable"])

    def test_tier2_to_tier3_clearcote_escalation(self) -> None:
        cf_html = "<html><title>Just a moment...</title><body>Checking your browser before accessing</body></html>"
        rendered_html = '<html><title>Real Page</title><body><a href="https://files.example/game.iso">Download game.iso</a></body></html>'
        solver = MagicMock()
        solver.render_page_sync.return_value = {"html": rendered_html, "final_url": "https://site.example/dl", "title": "Real Page", "engine": "clearcote"}

        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(cf_html, status=200)):
            res = orchestrate_explore("https://site.example/dl", solver_daemon=solver)

        solver.render_page_sync.assert_called_once()
        self.assertTrue(res["used_headless"])
        self.assertEqual(res["tier_used"], "clearcote:clearcote")
        self.assertIn("cloudflare_challenge", res["bot_signals"])
        self.assertEqual(res["total_elements"], 1)

    def test_terminal_page_detection(self) -> None:
        dead_html = '<html><title>Empty</title><body><a href="javascript:void(0)">Dead</a></body></html>'
        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(dead_html)):
            res = orchestrate_explore("https://dead.example/end", solver_daemon=None)
        self.assertTrue(res["terminal"])
        self.assertTrue(res["terminal_reason"])

    def test_verification_prompt_with_links_escalates_before_manual_handoff(self) -> None:
        html = "<title>Prove your humanity</title><a href='/help'>Help</a>"
        solver = MagicMock()
        solver.render_page_sync.side_effect = RuntimeError("browser unavailable")
        fallback = MagicMock()
        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(html)):
            result = orchestrate_explore("https://site.example/page", solver_daemon=solver, flaresolverr=fallback)
        self.assertEqual(solver.render_page_sync.call_count, 2)
        fallback.is_available.assert_not_called()
        self.assertEqual(result["gate_type"], "captcha_gate")

    def test_empty_forbidden_response_can_go_to_manual_verification(self) -> None:
        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse("", status=403)):
            result = orchestrate_explore("https://site.example/page")
        self.assertTrue(result["gated"])
        self.assertEqual(result["elements"], [])

    def test_self_submitting_interstitial_never_becomes_a_followable_result(self) -> None:
        url = "https://site.example/post"
        html = "<form method='post'></form><script>document.forms[0].submit()</script>"
        for outcome in ("unavailable", "failed", "missing_driver", "still_gated", "post"):
            with self.subTest(outcome=outcome):
                host_capability_cache.clear()
                solver = None if outcome == "unavailable" else MagicMock()
                if outcome == "failed":
                    solver.render_page_sync.side_effect = RuntimeError("browser unavailable")
                elif outcome == "missing_driver":
                    solver.render_page_sync.side_effect = ModuleNotFoundError(name="patchright")
                elif solver is not None:
                    rendered = html if outcome == "still_gated" else "<a href='/file.zip'>Download</a>"
                    solver.render_page_sync.return_value = {"html": rendered, "final_url": url}
                with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(html)):
                    result = orchestrate_explore(url, solver_daemon=solver)
                if solver is not None:
                    expected_calls = 1 if outcome == "post" else 2
                    self.assertEqual(solver.render_page_sync.call_count, expected_calls)
                self.assertEqual(result["used_headless"], outcome in ("still_gated", "post"))
                self.assertEqual(result["terminal"], outcome != "post")
                if outcome != "post":
                    self.assertEqual(result["gate_type"], "verification_gate")
                    self.assertEqual(result["elements"], [])
                if outcome == "missing_driver":
                    self.assertIn("Patchright driver is missing", result["terminal_reason"])

    def test_ordinary_forms_remain_available(self) -> None:
        for html in (
            "<form method='post'></form>",
            "<form action='/download'></form><script>document.forms[0].submit()</script>",
        ):
            with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(html)):
                result = orchestrate_explore("https://site.example/post")
            self.assertFalse(result["terminal"])
            self.assertEqual(result["total_elements"], 1)

    def test_post_render_captcha_gate_returns_clean_notice(self) -> None:
        gate_html = (
            "<html><title>Reddit - Prove your humanity</title>"
            "<body><a href='https://www.reddit.com/help/privacypolicy'>Privacy Policy</a></body></html>"
        )
        solver = MagicMock()
        solver.render_page_sync.return_value = {"html": gate_html, "final_url": "https://www.reddit.com/r/foss/x", "title": "Reddit - Prove your humanity", "engine": "clearcote"}
        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(gate_html)):
            res = orchestrate_explore("https://www.reddit.com/r/foss/x", solver_daemon=solver)
        self.assertTrue(res.get("gated"))
        self.assertEqual(res.get("gate_type"), "captcha_gate")
        self.assertEqual(res["elements"], [])
        self.assertIn("human verification", (res.get("terminal_reason") or "").lower())

    def test_tracking_param_cleanup_and_embedded_media(self) -> None:
        cleaned = strip_tracking_params("https://www.youtube.com/watch?v=abc&utm_source=x&fbclid=123&si=999")
        self.assertEqual(cleaned, "https://www.youtube.com/watch?v=abc")

        html = (
            "<html><body>"
            '<img src="https://i.redd.it/sample_post.png" alt="Demo screenshot" width="1200" height="800"/>'
            '<img src="https://example.com/avatar.png" width="32" height="32"/>'
            '<img src="data:image/svg+xml;base64,AAAA"/>'
            '<video><source src="https://cdn.example/clip.mp4" type="video/mp4"/></video>'
            "</body></html>"
        )
        cleaner = DomCleaner(base_url="https://example.com/post")
        cleaner.feed(html)
        urls = [e.target_url for e in cleaner.elements]
        self.assertIn("https://i.redd.it/sample_post.png", urls)
        self.assertIn("https://cdn.example/clip.mp4", urls)
        self.assertNotIn("https://example.com/avatar.png", urls)
        self.assertEqual(len(urls), 2)


class TestExploreAuth(unittest.TestCase):
    def test_basic_and_cookie_formats(self) -> None:
        auth = ExploreAuth(username="alice", password="secret", cookies="Cookie: sid=abc; theme=dark")
        hdrs = auth.http_headers("https://example.com/private")
        self.assertTrue(hdrs["Authorization"].startswith("Basic "))
        self.assertIn("sid=abc", hdrs["Cookie"])
        self.assertIn("theme=dark", hdrs["Cookie"])
        self.assertEqual(auth.playwright_credentials(), {"username": "alice", "password": "secret"})

        netscape = "# Netscape HTTP Cookie File\n.example.com\tTRUE\t/\tTRUE\t0\tsession_id\txyz123\n"
        ns_auth = ExploreAuth(cookies=netscape)
        self.assertEqual(ns_auth.parse_cookies(), {"session_id": "xyz123"})

    def test_saved_secret_roundtrip(self) -> None:
        store: dict[str, dict[str, str]] = {}
        secrets = MagicMock()
        secrets.set_provider_secrets.side_effect = lambda k, v: store.__setitem__(k, dict(v))
        secrets.get_provider_secrets.side_effect = lambda k: store.get(k, {})

        resolve_effective_auth("https://www.example.com/x", {"username": "bob", "password": "pw", "save_for_domain": True}, secrets)
        loaded = resolve_effective_auth("https://example.com/y", None, secrets)
        self.assertEqual(loaded.username, "bob")
        self.assertEqual(loaded.password, "pw")


if __name__ == "__main__":
    unittest.main()

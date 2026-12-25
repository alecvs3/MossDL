"""Unit tests for Explore v2 session, state machine, any-hop plugin interception, and confidence escalation."""

from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from engine import button_follower, http_client
from engine.element_scorer import MatrixElement
from engine.explore_orchestrator import orchestrate_explore
from engine.explore_session import HopSession
from engine.explore_state_machine import (
    PageStateKind,
    classify_hop_target,
    compute_confidence_margin,
    resolve_chain_dynamic,
)
from engine.host_capability import host_capability_cache
from engine.shortlink_resolver import RecursiveShortlinkResolver
from engine.telemetry import telemetry_bus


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


class _FakePage:
    """Minimal async Playwright-like Page double for unit-testing button_follower plugin handoff."""

    def __init__(self, start_url: str, *, after_click_url: str | None = None, candidates: list[dict] | None = None):
        self.url = start_url
        self._after_click_url = after_click_url
        self._candidates = candidates or []
        self.frames: list = []
        self.main_frame = object()
        self.clicked = 0

    async def route(self, _pattern, _handler):
        return None

    async def goto(self, url: str, wait_until: str = "domcontentloaded"):
        self.url = url

    async def evaluate(self, script: str):
        if "document.querySelectorAll" in script:
            return list(self._candidates)
        return "Ready"

    async def wait_for_event(self, _event: str, timeout: int = 10_000):
        await asyncio.sleep(0.01)
        return None

    def locator(self, _selector: str):
        page = self

        class _Loc:
            async def evaluate(self, _fn: str):
                return None

            async def click(self, timeout: int = 5000, no_wait_after: bool = True):
                page.clicked += 1
                if page._after_click_url:
                    page.url = page._after_click_url

        return _Loc()


class TestHopSession(unittest.TestCase):
    def setUp(self) -> None:
        http_client.clearance_cache.clear()

    def tearDown(self) -> None:
        http_client.clearance_cache.clear()

    def test_cookie_ua_continuity_and_clearance_cache_reuse(self) -> None:
        clearance_ua = "Mozilla/5.0 Clearcote/131.0"
        http_client.clearance_cache.set_clearance(
            "https://gate.example.com/step1",
            {"cf_clearance": "cf_tok_123"},
            clearance_ua,
        )

        session = HopSession(user_agent="Mozilla/5.0 DifferentUA/1.0")
        hdrs1 = session.headers_for("https://gate.example.com/step1")
        # Must reuse clearance_cache UA & cookie so user_agent_mismatch never occurs.
        self.assertEqual(hdrs1["User-Agent"], clearance_ua)
        self.assertEqual(session.user_agent, clearance_ua)
        self.assertIn("cf_clearance=cf_tok_123", hdrs1["Cookie"])

        # Record response cookies and referer progression.
        session.record_response(
            "https://gate.example.com/step1",
            {"Set-Cookie": "sid=abc999; Path=/; HttpOnly"},
            cookies={"step_token": "tok2"},
        )
        hdrs2 = session.headers_for("https://sub.gate.example.com/step2")
        # Another host, so only the origin; the page's own host gets its address.
        self.assertEqual(hdrs2["Referer"], "https://gate.example.com/")
        self.assertEqual(session.headers_for("https://gate.example.com/step2")["Referer"], "https://gate.example.com/step1")
        self.assertIn("cf_clearance=cf_tok_123", hdrs2["Cookie"])
        # Set without a Domain, so it stays on the host that set it.
        self.assertNotIn("sid=abc999", hdrs2["Cookie"])
        self.assertIn("sid=abc999", session.headers_for("https://gate.example.com/step2")["Cookie"])
        self.assertIn("step_token=tok2", hdrs2["Cookie"])

        # Syncing session cookies back to clearance_cache preserves unified UA.
        http_client.clearance_cache.clear()
        synced = session.sync_to_clearance_cache("https://gate.example.com/step2")
        self.assertTrue(synced)
        self.assertTrue(session.clearance_synced)
        cached = http_client.clearance_cache.get_clearance("https://gate.example.com/step2", user_agent=clearance_ua)
        self.assertIsNotNone(cached)
        self.assertEqual(cached.cookies.get("sid"), "abc999")
        self.assertEqual(cached.user_agent, clearance_ua)

    def test_loop_prevention_on_url_method_and_form_data(self) -> None:
        session = HopSession()
        url = "https://mirror.example/go?b=2&a=1#frag"
        self.assertFalse(session.has_visited(url, method="GET"))
        session.mark_visited(url, method="GET")
        # Query param order and fragment do not bypass loop detection.
        self.assertTrue(session.has_visited("https://mirror.example/go?a=1&b=2", method="GET"))
        # Different HTTP method is distinct.
        self.assertFalse(session.has_visited(url, method="POST", form_data={"step": "1"}))
        session.mark_visited(url, method="POST", form_data={"step": "1"})
        # Same POST payload is detected as a loop.
        self.assertTrue(session.has_visited(url, method="POST", form_data={"step": "1"}))
        # Different POST payload is allowed (multi-step form to same action URL).
        self.assertFalse(session.has_visited(url, method="POST", form_data={"step": "2"}))


class TestStateMachineClassification(unittest.TestCase):
    def test_classify_all_page_state_kinds(self) -> None:
        plugins = MagicMock()
        plugins.provider_for.side_effect = lambda u: "gofile" if "gofile.io" in u else "generic"
        media = MagicMock()
        media.available = True
        media.can_handle.side_effect = lambda u: "youtube.com" in u

        self.assertEqual(
            classify_hop_target(
                "https://cdn.example/dl",
                headers={"Content-Disposition": 'attachment; filename="mod.zip"', "Content-Type": "application/zip"},
            ).kind,
            PageStateKind.DIRECT_FILE,
        )
        plugin_cls = classify_hop_target("https://gofile.io/d/abc123", plugins=plugins)
        self.assertEqual(plugin_cls.kind, PageStateKind.PLUGIN_HOST)
        self.assertEqual(plugin_cls.provider, "gofile")

        media_cls = classify_hop_target("https://www.youtube.com/watch?v=123", plugins=plugins, media_extractor=media)
        self.assertEqual(media_cls.kind, PageStateKind.MEDIA_HOST)

        self.assertEqual(
            classify_hop_target("https://site.example/x", status=403, headers={"cf-mitigated": "challenge"}).kind,
            PageStateKind.BOT_GATE,
        )
        self.assertEqual(
            classify_hop_target("https://site.example/wait", html="<div>Please wait 5 seconds...</div>").kind,
            PageStateKind.WAITING_PAGE,
        )
        self.assertEqual(
            classify_hop_target("https://site.example/links", html='<a href="https://other.example/step2">Next</a>').kind,
            PageStateKind.INTERMEDIATE_LINKS,
        )
        self.assertEqual(
            classify_hop_target("https://site.example/empty", html="<html><body>Nothing here</body></html>").kind,
            PageStateKind.DEAD_END,
        )


class TestAnyHopPluginInterception(unittest.TestCase):
    def test_shortlink_resolver_stops_at_dedicated_plugin_mid_chain_with_session(self) -> None:
        plugins = MagicMock()
        plugins.provider_for.side_effect = lambda u: "mega" if "mega.nz" in u else "shortlink"
        session = HopSession()
        resolver = RecursiveShortlinkResolver(plugins=plugins, session=session)

        fetched_urls: list[str] = []

        def fake_fetch(url: str):
            fetched_urls.append(url)
            if "hop1.example" in url:
                return (
                    302,
                    "text/html",
                    {"Location": "https://mega.nz/file/abc#key", "Set-Cookie": "hop1=yes; Path=/"},
                    "",
                    url,
                )
            raise AssertionError(f"Should not fetch dedicated plugin URL: {url}")

        resolver.http_fetcher = fake_fetch
        final_url, hops = asyncio.run(resolver.resolve("https://hop1.example/go"))

        self.assertEqual(final_url, "https://mega.nz/file/abc#key")
        self.assertEqual(fetched_urls, ["https://hop1.example/go"])
        self.assertTrue(any(h.strategy == "plugin_handoff" and h.plugin_provider == "mega" for h in hops))
        self.assertEqual(session.cookies_for("https://hop1.example/go").get("hop1"), "yes")

    def test_resolve_chain_dynamic_plugin_handoff_and_loop_guard(self) -> None:
        plugins = MagicMock()
        plugins.provider_for.side_effect = lambda u: "mediafire" if "mediafire.com" in u else "generic"
        session = HopSession()
        resolver = RecursiveShortlinkResolver(plugins=plugins, session=session)
        resolver.http_fetcher = lambda u: (
            302,
            "text/html",
            {"Location": "https://www.mediafire.com/file/xyz/pack.zip", "Set-Cookie": "tok=77; Path=/"},
            "",
            u,
        )

        res = asyncio.run(resolve_chain_dynamic("https://short.example/abc", session=session, resolver=resolver, plugins=plugins))
        self.assertEqual(res.terminal_kind, PageStateKind.PLUGIN_HOST)
        self.assertEqual(res.provider, "mediafire")
        self.assertEqual(res.final_url, "https://www.mediafire.com/file/xyz/pack.zip")
        self.assertFalse(res.escalation_needed)

        # Calling again with the already-visited start URL triggers loop detection immediately.
        loop_res = asyncio.run(resolve_chain_dynamic("https://short.example/abc", session=session, resolver=resolver, plugins=plugins))
        self.assertEqual(loop_res.terminal_kind, PageStateKind.DEAD_END)
        self.assertEqual(loop_res.reason, "loop_detected")

    def test_button_follower_stops_cleanly_on_dedicated_plugin_after_click(self) -> None:
        plugins = MagicMock()
        plugins.provider_for.side_effect = lambda u: "gofile" if "gofile.io" in u else "generic"
        fake_page = _FakePage(
            "https://interstitial.example/step1",
            after_click_url="https://gofile.io/d/xyz789",
            candidates=[
                {
                    "index": 0,
                    "tag": "a",
                    "text": "Continue to Download",
                    "href": "https://gofile.io/d/xyz789",
                    "id": "dl-btn",
                    "classes": ["btn"],
                    "link_key": "",
                    "disabled": False,
                    "visible": True,
                    "area": 4000.0,
                }
            ],
        )

        with patch("engine.browser_solver.list_verdicts", return_value=AsyncMock(return_value=False)):
            result = asyncio.run(button_follower.follow(fake_page, "https://interstitial.example/step1", plugins=plugins))

        self.assertEqual(result.final_url, "https://gofile.io/d/xyz789")
        self.assertEqual(result.plugin_provider, "gofile")
        self.assertIsNone(result.error)
        self.assertEqual(fake_page.clicked, 1)
        self.assertTrue(any(h.strategy == "plugin_handoff:gofile" for h in result.hops))


class TestConfidenceMarginAndOrchestratorEscalation(unittest.TestCase):
    def setUp(self) -> None:
        host_capability_cache.clear()

    def test_compute_confidence_margin_low_vs_high(self) -> None:
        weak_items = [
            MatrixElement(id="1", tag="button", text="Continue", target_url="", host="site.example", score=40, category="secondary"),
            MatrixElement(id="2", tag="a", text="Info", target_url="https://site.example/info", host="site.example", score=38, category="secondary"),
        ]
        low = compute_confidence_margin(weak_items, has_scripts=True)
        self.assertTrue(low["low_confidence"])
        self.assertFalse(low["has_real_download"])
        self.assertEqual(low["top_score"], 40)
        self.assertEqual(low["margin"], 2)

        strong_items = [
            MatrixElement(
                id="3",
                tag="a",
                text="Download pack.zip",
                target_url="https://cdn.example/pack.zip",
                host="cdn.example",
                score=92,
                category="high_utility",
                file_kind="archives",
                followable=False,
            ),
        ]
        high = compute_confidence_margin(strong_items, has_scripts=True)
        self.assertFalse(high["low_confidence"])
        self.assertTrue(high["has_real_download"])

    def test_orchestrator_low_confidence_escalates_and_logs_telemetry(self) -> None:
        static_html = (
            "<html><title>Mod Page</title><body>"
            "<script src='/hydrate.js'></script>"
            "<a href='https://modsite.example/about'>About</a>"
            "<button>Load Options</button>"
            "</body></html>"
        )
        rendered_html = (
            "<html><title>Mod Page</title><body>"
            "<a href='https://cdn.modsite.example/super_mod_v2.zip'>Download super_mod_v2.zip (120 MB)</a>"
            "</body></html>"
        )
        solver = MagicMock()
        solver.render_page_sync.return_value = {
            "html": rendered_html,
            "final_url": "https://modsite.example/mod/1",
            "title": "Mod Page",
            "engine": "clearcote",
        }

        recorded_messages: list[str] = []
        orig_record = telemetry_bus.record

        def spy_record(*args, **kwargs):
            msg = kwargs.get("message") or (args[2] if len(args) > 2 else "")
            recorded_messages.append(str(msg))
            return orig_record(*args, **kwargs)

        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(static_html)), \
             patch.object(telemetry_bus, "record", side_effect=spy_record):
            res = orchestrate_explore("https://modsite.example/mod/1", solver_daemon=solver)

        solver.render_page_sync.assert_called_once()
        self.assertTrue(res["used_headless"])
        self.assertTrue(any("[EXPLORE_CASCADE] low_confidence_escalate" in m for m in recorded_messages))
        self.assertTrue(any("super_mod_v2.zip" in el["target_url"] for el in res["elements"]))


if __name__ == "__main__":
    unittest.main()

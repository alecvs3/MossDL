"""Unit tests for Step 3: warm-tab reuse, scoped WAF detection (H11), session healing (H12), and __cf_bm eviction (H14)."""
from __future__ import annotations

import asyncio
import time
import unittest
from unittest.mock import AsyncMock

from engine.browser_solver import BrowserSolverDaemon
from engine.explore_session import HopSession, HostSessionHealth
from engine.http_client import clearance_cache
from engine.page_state_detector import detect_bot_and_waf


class _FakeObj:
    def __init__(self, url: str = "") -> None:
        self.url = url
        self.closed = False
        self.unrouted: list[str] = []

    def is_closed(self) -> bool:
        return self.closed

    async def unroute(self, pattern: str) -> None:
        self.unrouted.append(pattern)

    async def close(self) -> None:
        self.closed = True


class Step3SessionAndWarmTabTests(unittest.TestCase):
    def setUp(self) -> None:
        clearance_cache.clear()

    def tearDown(self) -> None:
        clearance_cache.clear()

    def test_host_session_health_asymmetric_healing_and_terminal_retire(self) -> None:
        h = HostSessionHealth(host="cdn.test", max_error_score=3.0, max_age_seconds=60.0)
        self.assertTrue(h.is_usable())
        h.mark_bad()  # 1.0
        h.mark_bad()  # 2.0
        self.assertFalse(h.is_blocked)
        h.mark_good()  # 1.5
        self.assertAlmostEqual(h.error_score, 1.5)
        h.mark_bad()  # 2.5
        h.mark_bad()  # 3.5 -> blocked
        self.assertTrue(h.is_blocked)
        self.assertFalse(h.is_expired(now=h.created_at + 10.0))
        self.assertTrue(h.is_expired(now=h.created_at + 61.0))

        # Healing recovers non-retired transient block
        h.mark_good(heal=1.0)  # 2.5
        self.assertFalse(h.is_blocked)

        # Terminal retire cannot be healed
        h.retire("403_waf_ban")
        self.assertTrue(h.is_blocked)
        h.mark_good(heal=10.0)
        self.assertTrue(h.is_blocked)
        self.assertEqual(h.retire_reason, "403_waf_ban")

    def test_cf_mitigated_evicts_cf_bm_but_keeps_cf_clearance(self) -> None:
        url = "https://host.test/file/123"
        clearance_cache.set_clearance(url, {"cf_clearance": "good_tok", "__cf_bm": "stale_bm"}, "UA-Test")
        sess = HopSession()
        sess.cookies["host.test"] = {"cf_clearance": "good_tok", "__cf_bm": "stale_bm"}

        sess.record_response(url, headers={"CF-Mitigated": "challenge"})

        self.assertNotIn("__cf_bm", sess.cookies_for(url))
        self.assertEqual(sess.cookies_for(url).get("cf_clearance"), "good_tok")
        cached = clearance_cache.get_clearance(url, user_agent="UA-Test")
        self.assertIsNotNone(cached)
        self.assertNotIn("__cf_bm", cached.cookies)
        self.assertEqual(cached.cookies.get("cf_clearance"), "good_tok")

    def test_sync_from_browser_cookies_persists_domain_cookies(self) -> None:
        url = "https://dl.site.test/pack"
        sess = HopSession()
        ok = sess.sync_from_browser_cookies(
            url,
            [
                {"name": "cf_clearance", "value": "abc", "domain": ".site.test"},
                {"name": "other", "value": "xyz", "domain": "unrelated.test"},
            ],
            user_agent="UA-Browser",
        )
        self.assertTrue(ok)
        cached = clearance_cache.get_clearance(url, user_agent="UA-Browser")
        self.assertIsNotNone(cached)
        self.assertEqual(cached.cookies, {"cf_clearance": "abc"})

    def test_h11_scoped_waf_ignores_embedded_widgets_on_rich_page_but_catches_full_gate(self) -> None:
        rich_links = "\n".join(f'<a href="https://mirror{i}.test/file.zip">Mirror {i}</a>' for i in range(6))
        rich_page = f"""
        <html><body>
          <main>{rich_links}</main>
          <form class="comment-form" action="/comment">
            <div class="cf-turnstile"></div>
            <button type="submit">Post Comment</button>
          </form>
          <footer><div class="cf-turnstile"></div></footer>
          <script>window._cfg = {{ awswaf: false }};</script>
        </body></html>
        """
        sigs, vendor = detect_bot_and_waf(200, {}, rich_page)
        self.assertNotIn("cloudflare_challenge", sigs)
        self.assertNotIn("aws_waf", sigs)
        self.assertIsNone(vendor)

        # Opposite: real full-page Turnstile interstitial MUST still be caught
        full_gate = """
        <html><head><title>Just a moment...</title></head>
        <body><form action="/challenge"><div class="cf-turnstile"></div></form></body></html>
        """
        sigs_gate, vendor_gate = detect_bot_and_waf(403, {"cf-mitigated": "challenge"}, full_gate)
        self.assertIn("cloudflare_challenge", sigs_gate)
        self.assertEqual(vendor_gate, "cloudflare")

        # Opposite: real AWS WAF with header MUST still be caught
        sigs_aws, vendor_aws = detect_bot_and_waf(403, {"x-amzn-waf-action": "challenge"}, "<script>awswaf</script>")
        self.assertIn("aws_waf_header", sigs_aws)
        self.assertEqual(vendor_aws, "aws_waf")

    def test_warm_tab_pool_stash_pop_ttl_and_cap(self) -> None:
        daemon = BrowserSolverDaemon()
        daemon._warm_tab_max = 2
        daemon._warm_tab_ttl = 10.0

        async def run() -> None:
            c1, p1 = _FakeObj(), _FakeObj("https://a.test/1")
            c2, p2 = _FakeObj(), _FakeObj("https://b.test/2")
            c3, p3 = _FakeObj(), _FakeObj("https://c.test/3")

            self.assertTrue(await daemon._stash_warm_tab("https://a.test/1#frag", None, c1, p1))
            self.assertTrue(await daemon._stash_warm_tab("https://b.test/2", None, c2, p2))
            # Stashing 3rd evicts oldest (a.test/1)
            self.assertTrue(await daemon._stash_warm_tab("https://c.test/3", None, c3, p3))
            self.assertTrue(p1.closed and c1.closed)
            self.assertEqual(len(daemon._warm_tabs), 2)

            # Popping b.test/2 returns live ctx+page and clears narrow solver route
            popped = await daemon._pop_warm_tab("https://b.test/2#other", None)
            self.assertIsNotNone(popped)
            self.assertIs(popped[0], c2)
            self.assertIs(popped[1], p2)
            self.assertEqual(p2.unrouted, ["**/*"])

            # Route mismatch does not pop c.test/3
            self.assertIsNone(await daemon._pop_warm_tab("https://c.test/3", "http://proxy:8080"))
            # Expired TTL reaps c.test/3
            key_c = daemon._warm_tab_key("https://c.test/3", None)
            daemon._warm_tabs[key_c] = (c3, p3, time.monotonic() - 1.0)
            self.assertIsNone(await daemon._pop_warm_tab("https://c.test/3", None))
            self.assertTrue(p3.closed and c3.closed)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()

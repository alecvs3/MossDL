"""Unit tests for engine.page_state_detector and explore_orchestrator integration."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from engine.dom_cleaner import DomCleaner
from engine.explore_orchestrator import detect_bot_protection, orchestrate_explore
from engine.host_capability import host_capability_cache
from engine.page_state_detector import (
    LIVE_UNLOCK_PROBE_JS,
    PageGateReport,
    analyze_page_state,
    detect_bot_and_waf,
    detect_waiting_page,
)
from engine.timer_detector import TimerDetector
from engine.timer_skipper.policy import extract_static_redirect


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


class TestWafAndBotFingerprinting(unittest.TestCase):
    def test_cloudflare_variants(self) -> None:
        signals, vendor = detect_bot_and_waf(
            403,
            {"cf-mitigated": "challenge"},
            "<html><title>Just a moment...</title><script src='/cdn-cgi/challenge-platform/h/b'></script></html>",
        )
        self.assertEqual(vendor, "cloudflare")
        self.assertIn("http_403", signals)
        self.assertIn("cf_mitigated_header", signals)
        self.assertIn("cloudflare_challenge", signals)

        report = analyze_page_state(200, {}, "<div class='cf-turnstile'></div>")
        self.assertEqual(report.waf_vendor, "cloudflare")
        self.assertTrue(report.captcha_detected)
        self.assertTrue(report.requires_browser)
        self.assertTrue(report.requires_manual)

    def test_ddos_guard(self) -> None:
        signals, vendor = detect_bot_and_waf(
            503,
            {"Server": "ddos-guard"},
            "<html><body>Checking your browser before accessing example.com</body></html>",
        )
        self.assertEqual(vendor, "ddos_guard")
        self.assertIn("http_503", signals)
        self.assertIn("ddos_guard", signals)

    def test_sucuri(self) -> None:
        signals, vendor = detect_bot_and_waf(
            403,
            {"X-Sucuri-ID": "12004", "Server": "Sucuri/Cloudproxy"},
            "<html><title>Access Denied - Sucuri Website Firewall</title></html>",
        )
        self.assertEqual(vendor, "sucuri")
        self.assertIn("sucuri_header", signals)
        self.assertIn("sucuri_waf", signals)

    def test_imperva_incapsula(self) -> None:
        signals, vendor = detect_bot_and_waf(
            200,
            {"X-Iinfo": "10-123456-0 0NNN RT"},
            "<html><iframe src='/_Incapsula_Resource?SWJIYLWA=719'></iframe><p>Incapsula incident ID: 999</p></html>",
        )
        self.assertEqual(vendor, "imperva")
        self.assertIn("imperva_header", signals)
        self.assertIn("imperva_waf", signals)

    def test_akamai_bot_manager(self) -> None:
        signals, vendor = detect_bot_and_waf(403, {"akamai-grn": "0.abcd1234"}, "<html>Access Denied</html>")
        self.assertEqual(vendor, "akamai")
        self.assertIn("akamai_bot_manager", signals)

        signals_cookie, vendor_cookie = detect_bot_and_waf(
            403,
            {"Set-Cookie": "_abck=xyz~-1~; bm_sz=123"},
            "<html>Blocked</html>",
        )
        self.assertEqual(vendor_cookie, "akamai")
        self.assertIn("akamai_bot_manager", signals_cookie)

        # HTTP 200 without 403 should not false-positive on normal Akamai pages
        clean_signals, clean_vendor = detect_bot_and_waf(
            200,
            {"akamai-grn": "0.ok", "Set-Cookie": "bm_sz=123"},
            "<html><body><a href='/file.zip'>Download</a></body></html>",
        )
        self.assertEqual(clean_signals, [])
        self.assertIsNone(clean_vendor)

    def test_aws_waf(self) -> None:
        signals, vendor = detect_bot_and_waf(
            202,
            {"x-amzn-waf-action": "challenge"},
            "<html><script src='https://abc.edge.sdk.awswaf.com/challenge.js'></script></html>",
        )
        self.assertEqual(vendor, "aws_waf")
        self.assertIn("aws_waf_header", signals)
        self.assertIn("aws_waf", signals)

        report = analyze_page_state(405, {}, "<div id='aws-waf-captcha'></div>")
        self.assertEqual(report.waf_vendor, "aws_waf")
        self.assertTrue(report.captcha_detected)

    def test_datadome(self) -> None:
        signals, vendor = detect_bot_and_waf(
            403,
            {"x-datadome": "protected"},
            "<iframe src='https://geo.captcha-delivery.com/captcha/?initialCid=abc'></iframe>",
        )
        self.assertEqual(vendor, "datadome")
        self.assertIn("datadome_header", signals)
        self.assertIn("datadome_challenge", signals)

    def test_perimeterx_human(self) -> None:
        signals, vendor = detect_bot_and_waf(
            403,
            {"x-px-blocked": "1"},
            "<html><body><div id='px-captcha'></div><p>Protected by HUMAN Security</p></body></html>",
        )
        self.assertEqual(vendor, "perimeterx")
        self.assertIn("perimeterx_header", signals)
        self.assertIn("perimeterx_challenge", signals)

    def test_vercel_and_fastly_checkpoints(self) -> None:
        v_signals, v_vendor = detect_bot_and_waf(
            429,
            {"x-vercel-mitigated": "challenge"},
            "<html><title>Vercel Security Checkpoint</title></html>",
        )
        self.assertEqual(v_vendor, "vercel")
        self.assertIn("vercel_checkpoint", v_signals)

        f_signals, f_vendor = detect_bot_and_waf(503, {}, "<html><body>fastly-error: shield blocked</body></html>")
        self.assertEqual(f_vendor, "fastly")
        self.assertIn("fastly_checkpoint", f_signals)

    def test_pow_gates_anubis_and_goaway(self) -> None:
        for html in (
            "<html><title>Anubis</title><body>Making sure you're not a bot</body></html>",
            "<html><body><div id='anubis_challenge'>Proof of Work required</div></body></html>",
            "<html><body>GoAway challenge active</body></html>",
        ):
            signals, vendor = detect_bot_and_waf(200, {}, html)
            self.assertEqual(vendor, "pow_gate")
            self.assertIn("pow_gate", signals)

    def test_generic_captcha_reddit_and_js_challenge_form(self) -> None:
        for snippet in (
            '<script src="https://hcaptcha.com/1/api.js"></script>',
            '<div class="g-recaptcha" data-sitekey="x"></div>',
            '<script src="https://client-api.arkoselabs.com/fc/api/"></script>',
            '<div id="funcaptcha"></div>',
            "<p>Please verify you are human</p>",
            "<p>Are you a robot?</p>",
        ):
            report = analyze_page_state(200, {}, snippet)
            self.assertIn("captcha_gate", report.bot_signals)
            self.assertTrue(report.captcha_detected)
            self.assertTrue(report.requires_manual)

        r_signals, r_vendor = detect_bot_and_waf(403, {}, "Whoa there, pardner! You've been blocked by network security.")
        self.assertEqual(r_vendor, "reddit")
        self.assertIn("reddit_block", r_signals)

        f_signals, _ = detect_bot_and_waf(200, {}, "<form method='post'></form><script>document.forms[0].submit()</script>")
        self.assertIn("js_challenge_form", f_signals)

    def test_login_gate_and_clean_page(self) -> None:
        login_report = analyze_page_state(200, {}, "<html><body>Please log in to continue</body></html>")
        self.assertTrue(login_report.login_detected)
        self.assertTrue(login_report.requires_manual)

        clean_html = '<html><body><a href="https://cdn.example/app.zip">Download app.zip</a></body></html>'
        cleaner = DomCleaner(base_url="https://clean.example")
        cleaner.feed(clean_html)
        report = analyze_page_state(200, {}, clean_html, cleaner=cleaner)
        self.assertIsInstance(report, PageGateReport)
        self.assertEqual(report.bot_signals, [])
        self.assertEqual(report.waiting_signals, [])
        self.assertFalse(report.requires_browser)
        self.assertFalse(report.requires_manual)
        self.assertIsNone(report.waf_vendor)
        self.assertIsNone(report.wait_seconds_hint)


class TestStaticWaitingAndCountdownDetection(unittest.TestCase):
    def test_meta_refresh_extracts_seconds_hint(self) -> None:
        html = '<html><head><meta http-equiv="refresh" content="5;url=https://cdn.example/file.zip"></head><body>Redirecting...</body></html>'
        signals, hint = detect_waiting_page(html)
        self.assertIn("meta_refresh_wait", signals)
        self.assertEqual(hint, 5)

        html_rev = '<html><head><meta content="8; url=/next" http-equiv="refresh"></head></html>'
        signals_rev, hint_rev = detect_waiting_page(html_rev)
        self.assertIn("meta_refresh_wait", signals_rev)
        self.assertEqual(hint_rev, 8)

    def test_js_settimeout_unlock_and_delay_hint(self) -> None:
        html = (
            "<html><body><button id='dl' disabled>Download</button>"
            "<script>setTimeout(function(){ document.getElementById('dl').disabled = false; }, 6000);</script>"
            "</body></html>"
        )
        signals, hint = detect_waiting_page(html)
        self.assertIn("js_countdown_unlock", signals)
        self.assertIn("disabled_download_wait", signals)
        self.assertEqual(hint, 6)

        html_loc = "<script>setInterval(function(){ if(--t<=0) location.href='/dl/pack.zip'; }, 1000);</script>"
        signals_loc, _ = detect_waiting_page(html_loc)
        self.assertIn("js_countdown_unlock", signals_loc)

    def test_countdown_dom_attributes_and_cleaner_flag(self) -> None:
        html = '<html><body><div id="countdown" data-wait="12">Please wait 12 seconds</div></body></html>'
        cleaner = DomCleaner(base_url="https://wait.example")
        cleaner.feed(html)
        cleaner.has_countdown_timer = True
        signals, hint = detect_waiting_page(html, cleaner=cleaner)
        self.assertIn("countdown_dom_attr", signals)
        self.assertIn("countdown_timer", signals)
        self.assertEqual(hint, 12)

    def test_disabled_download_button(self) -> None:
        html = '<html><body><button type="submit" disabled>Please wait to generate download link</button></body></html>'
        signals, _ = detect_waiting_page(html)
        self.assertIn("disabled_download_wait", signals)

    def test_live_unlock_probe_js_and_telemetry(self) -> None:
        self.assertIn("countdown_seconds", LIVE_UNLOCK_PROBE_JS)
        self.assertIn("disabled_buttons", LIVE_UNLOCK_PROBE_JS)
        self.assertIn("enabled_links", LIVE_UNLOCK_PROBE_JS)
        self.assertTrue(LIVE_UNLOCK_PROBE_JS.strip().startswith("() =>"))

        with patch("engine.page_state_detector.telemetry_bus.record") as mock_record:
            analyze_page_state(403, {"cf-mitigated": "challenge"}, "<html><title>Just a moment...</title></html>")
        mock_record.assert_called_once()
        kwargs = mock_record.call_args.kwargs
        self.assertEqual(kwargs["message"], "[PAGE_STATE_DETECTED]")
        self.assertEqual(kwargs["context"]["waf_vendor"], "cloudflare")


class TestRefreshOnlyCountsWhereABrowserReadsIt(unittest.TestCase):
    """A refresh spelled in text that a browser does not act on is not a waiting page."""

    REFRESH = '<meta http-equiv="refresh" content="0; url=https://example.test/next">'
    ANTI_COPY = (
        '<script>if("exam"+"ple.test"!==document.domain){ document.write('
        '\'<meta http-equiv="refresh" content="0; url=https://exam\'+\'ple.test">\');}</script>'
    )

    def signals(self, html: str) -> list[str]:
        return detect_waiting_page(html)[0]

    def test_text_that_is_not_a_tag(self) -> None:
        for html in (
            self.ANTI_COPY,
            f"<!-- {self.REFRESH} -->",
            f"<noscript>{self.REFRESH}</noscript>",
            f"<template><div>{self.REFRESH}</div></template>",
            f"<textarea>{self.REFRESH}</textarea>",
            f"<script type='text/template'>document.write(\'{self.REFRESH}\')</script>",
            f"<script>function later() {{ document.write(\'{self.REFRESH}\'); }}</script>",
            f"<script>var tpl = \'{self.REFRESH}\';</script>",
        ):
            with self.subTest(html=html):
                self.assertEqual(self.signals(f"<html><head>{html}</head></html>"), [])

    def test_real_refresh(self) -> None:
        for html in (
            self.REFRESH,
            self.ANTI_COPY + self.REFRESH,
            "<!-- old --><noscript>x</noscript><template></template>" + self.REFRESH,
            '<meta content="5" http-equiv=refresh />',
        ):
            with self.subTest(html=html):
                self.assertEqual(self.signals(html), ["meta_refresh_wait"])

    def test_unconditional_write_still_counts(self) -> None:
        html = (
            '<script type="text/javascript"><!--\n'
            'document.write(\'<meta http-equiv="refresh" content="7; url=https://exam\' + "ple.test\\">");\n'
            "//--></script>"
        )
        self.assertEqual(detect_waiting_page(html), (["meta_refresh_wait"], 7))

    def test_other_waiting_signals_unchanged(self) -> None:
        html = (
            self.ANTI_COPY
            + '<div id="countdown" data-wait="9"></div><button disabled>Please wait</button>'
            + "<script>setTimeout(function(){ location.href = '/go' }, 9000)</script>"
        )
        self.assertEqual(
            self.signals(html), ["js_countdown_unlock", "countdown_dom_attr", "disabled_download_wait"],
        )

    def test_timer_readers_ignore_it_too(self) -> None:
        inert = f"<!-- {self.REFRESH.replace('0;', '15;')} -->"
        live = self.REFRESH.replace("0;", "15;")
        self.assertIsNone(extract_static_redirect(inert))
        self.assertEqual(extract_static_redirect(inert + live), "https://example.test/next")
        sources = [c.source for c in TimerDetector.detect_candidates(inert)]
        self.assertNotIn("meta_refresh", sources)
        self.assertIn("meta_refresh", [c.source for c in TimerDetector.detect_candidates(live)])


class TestOrchestratorIntegration(unittest.TestCase):
    def setUp(self) -> None:
        host_capability_cache.clear()

    def test_detect_bot_protection_includes_waiting_and_waf_signals(self) -> None:
        wait_html = (
            '<html><head><meta http-equiv="refresh" content="5;url=/file.zip"></head>'
            '<body><button disabled>Wait for download</button></body></html>'
        )
        cleaner = DomCleaner(base_url="https://wait.example/dl")
        cleaner.feed(wait_html)
        sigs = detect_bot_protection(200, {}, wait_html, cleaner)
        self.assertIn("meta_refresh_wait", sigs)
        self.assertIn("disabled_download_wait", sigs)

        anubis_html = "<html><title>Anubis</title><body>Making sure you're not a bot</body></html>"
        anubis_cleaner = DomCleaner(base_url="https://pow.example/dl")
        anubis_cleaner.feed(anubis_html)
        pow_sigs = detect_bot_protection(200, {}, anubis_html, anubis_cleaner)
        self.assertIn("pow_gate", pow_sigs)

    def test_waiting_page_auto_escalates_to_clearcote(self) -> None:
        wait_html = (
            '<html><head><title>Preparing download</title>'
            '<meta http-equiv="refresh" content="5;url=https://wait.example/ready"></head>'
            '<body><button disabled>Wait for download link</button></body></html>'
        )
        unlocked_html = (
            '<html><head><title>Ready</title></head>'
            '<body><a href="https://cdn.example/archive.zip">Download archive.zip</a></body></html>'
        )
        solver = MagicMock()
        solver.render_page_sync.return_value = {
            "html": unlocked_html,
            "final_url": "https://wait.example/ready",
            "title": "Ready",
            "engine": "clearcote",
        }
        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(wait_html)):
            res = orchestrate_explore("https://wait.example/dl", solver_daemon=solver)

        solver.render_page_sync.assert_called_once()
        self.assertTrue(res["used_headless"])
        self.assertIn("meta_refresh_wait", res["bot_signals"])
        self.assertIn("disabled_download_wait", res["bot_signals"])
        self.assertFalse(res.get("gated"))
        self.assertEqual(res["elements"][0]["target_url"], "https://cdn.example/archive.zip")


if __name__ == "__main__":
    unittest.main()

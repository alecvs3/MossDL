"""Unit tests for TimerDetector classification, signed tokens, and anti-FP gates."""

from __future__ import annotations

import unittest

from engine.timer_detector import TimerDetector


class TestTimerDetector(unittest.TestCase):
    def test_datanodes_har_snippet_is_server_signed_5s(self) -> None:
        html = """
        <download-countdown :countdown="5"
            code="si237zwxt1b1" referer="https://datanodes.to/download"
            has-countdown="true" :auto-start="true"
            dl-token="1797904778.5.3e62ca82e1c4ebbf60842061">
        </download-countdown>
        <div class="cf-turnstile" data-sitekey="0x4AAAAAAD8U9nktqncPIkBM"></div>
        """
        cls = TimerDetector.classify_page(html)
        self.assertTrue(cls.has_timer)
        self.assertEqual(cls.seconds, 5)
        self.assertEqual(cls.enforcement, "server_signed")
        self.assertEqual(cls.anti_bot_marker, "cf_turnstile")
        self.assertFalse(cls.can_fast_forward)
        self.assertEqual(cls.disqualifier, "server_signed_token")

    def test_signed_token_without_turnstile_still_blocks_fast_forward(self) -> None:
        html = '<input type="hidden" name="dl_token" value="1797904778.12.abcdef0123456789abcdef">'
        cls = TimerDetector.classify_page(html)
        self.assertTrue(cls.has_timer)
        self.assertEqual(cls.seconds, 12)
        self.assertEqual(cls.enforcement, "server_signed")
        self.assertIsNone(cls.anti_bot_marker)
        self.assertFalse(cls.can_fast_forward)

    def test_retry_after_header_is_server_hard(self) -> None:
        cls = TimerDetector.classify_page("<html><body>Please wait 5 seconds</body></html>", {"Retry-After": "30"})
        self.assertTrue(cls.has_timer)
        self.assertEqual(cls.seconds, 30)
        self.assertEqual(cls.enforcement, "server_hard")
        self.assertFalse(cls.can_fast_forward)

    def test_json_wait_is_server_hard(self) -> None:
        cls = TimerDetector.classify_page('{"error":"slow down","retry_after":15}')
        self.assertTrue(cls.has_timer)
        self.assertEqual(cls.seconds, 15)
        self.assertEqual(cls.enforcement, "server_hard")
        self.assertFalse(cls.can_fast_forward)

    def test_pure_client_countdown_is_fast_forward_eligible(self) -> None:
        html = '<div id="countdown">7</div><button id="dl" disabled>Download</button>'
        cls = TimerDetector.classify_page(html)
        self.assertTrue(cls.has_timer)
        self.assertEqual(cls.seconds, 7)
        self.assertEqual(cls.enforcement, "client_likely")
        self.assertTrue(cls.can_fast_forward)
        self.assertIsNone(cls.disqualifier)

    def test_meta_refresh_is_client_likely(self) -> None:
        html = '<meta http-equiv="refresh" content="5; url=https://example.com/file.zip">'
        cls = TimerDetector.classify_page(html)
        self.assertTrue(cls.has_timer)
        self.assertEqual(cls.seconds, 5)
        self.assertEqual(cls.enforcement, "client_likely")
        self.assertTrue(cls.can_fast_forward)

    def test_anti_bot_markers_block_fast_forward(self) -> None:
        samples = [
            ('<script src="https://challenges.cloudflare.com/turnstile/v0/api.js"></script>', "cf_turnstile"),
            ('<script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script>', "cf_challenge"),
            ('<script src="https://hcaptcha.com/1/api.js"></script>', "hcaptcha"),
            ('<div class="g-recaptcha" data-sitekey="abc"></div>', "recaptcha"),
        ]
        for marker_html, expected in samples:
            html = f'<span id="timer">5</span>{marker_html}'
            cls = TimerDetector.classify_page(html)
            self.assertEqual(cls.anti_bot_marker, expected)
            self.assertFalse(cls.can_fast_forward)
            self.assertEqual(cls.disqualifier, f"anti_bot:{expected}")

    def test_ad_tracker_settimeout_is_disqualified(self) -> None:
        html = """
        <script>
        // google analytics beacon
        window.gtag('config', 'G-123');
        setTimeout(function() { sendAnalytics(); }, 5000);
        </script>
        """
        candidates = TimerDetector.detect_candidates(html)
        self.assertTrue(all(not c.valid for c in candidates))
        self.assertTrue(any(c.disqualifier == "ad_tracker_context" for c in candidates))
        cls = TimerDetector.classify_page(html)
        self.assertFalse(cls.has_timer)
        self.assertFalse(cls.can_fast_forward)

    def test_prose_wait_text_alone_is_unknown_not_client_likely(self) -> None:
        html = "<p>Install takes about 10 seconds to finish.</p>"
        cls = TimerDetector.classify_page(html)
        self.assertFalse(cls.can_fast_forward)

    def test_back_compat_detect_from_html(self) -> None:
        html = '<div data-countdown="8"></div>'
        res = TimerDetector.detect_from_html(html)
        self.assertTrue(res.has_timer)
        self.assertEqual(res.seconds_remaining, 8)
        self.assertEqual(res.detection_source, "data_attribute")


if __name__ == "__main__":
    unittest.main()

import unittest

from engine.capture import normalize_candidate
from engine.linkgrabber import extract_urls
from engine.service import _normalize_input_url
from engine.url_cleanup import strip_tracking_params


class UrlCleanupTests(unittest.TestCase):
    def test_engine_intake_and_clipboard(self):
        for raw, expected in [
            # Google's Analytics URL builder documentation.
            ("http://www.example.com/?utm_source=newsletter1&utm_medium=email&utm_campaign=summer-sale",
             "http://www.example.com/"),
            ("https://youtu.be/abc?si=share&t=90#clip", "https://youtu.be/abc?t=90#clip"),
            ("https://mega.nz/file/abc?fbclid=123#decryption-key", "https://mega.nz/file/abc#decryption-key"),
            ("https://example.org/?%75Tm_medium=ad&flag&a=%2f&a=a%20b&empty=&ttclid=x#",
             "https://example.org/?flag&a=%2f&a=a%20b&empty=#"),
            ("https://youtube.com.example.org/?si=42&share_id=x&ref=page&utm_grid=4&gclid=ad",
             "https://youtube.com.example.org/?si=42&share_id=x&ref=page&utm_grid=4"),
        ]:
            with self.subTest(raw=raw):
                self.assertEqual(_normalize_input_url(raw), expected)
                self.assertEqual(extract_urls(raw + " " + expected), [expected])
                self.assertEqual(strip_tracking_params(expected), expected)

    def test_protected_urls_are_opaque(self):
        for query in ["X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Signature=123",
                      "X-Goog-Signature=abc", "sv=1&%73ig=a%2Fb", "__cf_chl_tk=challenge",
                      "Policy=encoded&Key-Pair-Id=123", "access_token=key"]:
            url = "https://files.example.org/object?utm_source=ad&" + query + "#key"
            self.assertEqual(_normalize_input_url(url), url)
        magnet = "magnet:?xt=urn:btih:abc&utm_source=custom"
        self.assertEqual(strip_tracking_params(magnet), magnet)

    def test_capture_preserves_functional_query_spelling(self):
        raw = "https://files.example.org/object?flag&id=a%2fb&id=a%20b&fbclid=ad"
        self.assertEqual(normalize_candidate({"url": raw}).url, raw.split("&fbclid")[0])

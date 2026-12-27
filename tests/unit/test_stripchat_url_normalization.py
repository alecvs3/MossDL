from __future__ import annotations

import unittest

from engine.media_extractor import MediaExtractor, _normalize_extractor_url


class TestStripchatUrlNormalization(unittest.TestCase):
    def test_normalizes_localized_stripchat_performer_urls(self) -> None:
        self.assertEqual(
            _normalize_extractor_url("https://fr.stripchat.com/ExampleModel"),
            "https://stripchat.com/ExampleModel",
        )
        self.assertEqual(
            _normalize_extractor_url("https://www.stripchat.com/ExampleModel?ref=1"),
            "https://stripchat.com/ExampleModel?ref=1",
        )
        self.assertEqual(
            _normalize_extractor_url("https://m.stripchat.com/ExampleModel"),
            "https://stripchat.com/ExampleModel",
        )
        self.assertEqual(
            _normalize_extractor_url("https://pt-br.stripchat.com/ExampleModel"),
            "https://stripchat.com/ExampleModel",
        )
        # Bare homepage without a performer path is left unchanged so it does not falsely match.
        self.assertEqual(
            _normalize_extractor_url("https://fr.stripchat.com/"),
            "https://fr.stripchat.com/",
        )
        self.assertEqual(
            _normalize_extractor_url("https://example.com/watch"),
            "https://example.com/watch",
        )

    def test_media_extractor_can_handle_localized_stripchat_stream(self) -> None:
        extractor = MediaExtractor()
        self.assertTrue(extractor.can_handle("https://fr.stripchat.com/ExampleModel"))
        self.assertTrue(extractor.can_handle("https://stripchat.com/ExampleModel"))
        self.assertFalse(extractor.can_handle("https://fr.stripchat.com/"))


if __name__ == "__main__":
    unittest.main()

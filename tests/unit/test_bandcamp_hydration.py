"""Focused unit tests for Bandcamp resolved_items hydration and challenge short-circuit."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from engine.media_extractor import MediaExtractor, is_client_challenge_error  # noqa: E402
from engine.media_hydrator import hydrate_bandcamp_album  # noqa: E402
from engine.models import ResolvedItem  # noqa: E402


class BandcampHydrationTests(unittest.TestCase):
    def test_solved_bandcamp_returns_resolved_items_for_plugins(self) -> None:
        extractor = MediaExtractor()
        extractor._available = True
        fake_album = {
            "title": "Birthing",
            "uploader": "Swans",
            "thumbnail": "https://f4.bcbits.com/img/a123_10.jpg",
            "entries": [
                {
                    "title": "The Healers",
                    "url": "https://swans.bandcamp.com/track/the-healers",
                    "stream_url": "https://t4.bcbits.com/stream/1",
                    "track_number": 1,
                    "artist": "Swans",
                },
                {
                    "title": "I Am a Tower",
                    "url": "https://swans.bandcamp.com/track/i-am-a-tower",
                    "stream_url": "https://t4.bcbits.com/stream/2",
                    "track_number": 2,
                    "artist": "Swans",
                },
            ],
        }
        with (
            mock.patch("engine.media_hydrator.hydrate_bandcamp_album", return_value=fake_album),
            mock.patch.object(extractor, "_get_info", side_effect=AssertionError("yt-dlp must not run")),
        ):
            res = extractor.extract("https://swans.bandcamp.com/album/birthing", user_agent="TestUA")

        self.assertIsNotNone(res)
        items = res["resolved_items"]
        self.assertEqual(len(items), 2)
        self.assertIsInstance(items[0], ResolvedItem)
        self.assertIs(res["resolved_item"], items[0])
        self.assertEqual(items[0].display_name, "01 - The Healers.mp3")
        self.assertEqual(items[0].direct_url, "https://t4.bcbits.com/stream/1")
        self.assertEqual(items[1].display_name, "02 - I Am a Tower.mp3")
        self.assertEqual(items[0].headers, {"User-Agent": "TestUA"})

    def test_bandcamp_challenge_short_circuits_without_ytdlp(self) -> None:
        extractor = MediaExtractor()
        extractor._available = True

        fake_resp = mock.MagicMock(status_code=403, text="<html><title>Client Challenge</title></html>")
        with (
            mock.patch("engine.media_hydrator.get_cached_solved_html", return_value=None),
            mock.patch("curl_cffi.requests.get", return_value=fake_resp) as mock_get,
            mock.patch.object(extractor, "_get_info", side_effect=AssertionError("yt-dlp must be skipped")),
        ):
            res = extractor.extract("https://swans.bandcamp.com/album/birthing")

        self.assertIsNone(res)
        self.assertEqual(mock_get.call_count, 1)
        self.assertTrue(is_client_challenge_error(extractor.last_error))
        self.assertEqual(extractor.last_error, "Got client challenge webpage response")

    def test_hydrate_bandcamp_album_reports_200_challenge_html(self) -> None:
        challenges: list[str] = []
        fake_resp = mock.MagicMock(status_code=200, text="<html><title>Client Challenge</title></html>")
        with (
            mock.patch("engine.media_hydrator.get_cached_solved_html", return_value=None),
            mock.patch("curl_cffi.requests.get", return_value=fake_resp),
        ):
            res = hydrate_bandcamp_album("https://swans.bandcamp.com/album/birthing", challenge_out=challenges)

        self.assertIsNone(res)
        self.assertEqual(len(challenges), 1)


if __name__ == "__main__":
    unittest.main()

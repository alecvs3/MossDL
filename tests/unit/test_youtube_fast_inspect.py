"""Unit tests for fast single-GET YouTube video inspection."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from engine.youtube_fast_inspect import _extract_player_response, extract_youtube_video_id


class TestYoutubeFastInspect(unittest.TestCase):
    def test_extract_youtube_video_id_variants(self) -> None:
        self.assertEqual(extract_youtube_video_id("https://www.youtube.com/watch?v=-sGBeJfB8MU"), "-sGBeJfB8MU")
        self.assertEqual(extract_youtube_video_id("https://youtu.be/-sGBeJfB8MU?t=12"), "-sGBeJfB8MU")
        self.assertEqual(extract_youtube_video_id("https://youtube.com/shorts/-sGBeJfB8MU"), "-sGBeJfB8MU")
        self.assertEqual(extract_youtube_video_id("https://music.youtube.com/watch?v=-sGBeJfB8MU"), "-sGBeJfB8MU")
        self.assertIsNone(extract_youtube_video_id("https://www.youtube.com/watch?v=-sGBeJfB8MU&list=PL123", allow_playlist=True))
        self.assertEqual(extract_youtube_video_id("https://www.youtube.com/watch?v=-sGBeJfB8MU&list=PL123", allow_playlist=False), "-sGBeJfB8MU")
        self.assertIsNone(extract_youtube_video_id("https://vimeo.com/123456"))

    def test_extract_player_response_handles_semicolons_in_description(self) -> None:
        payload = {
            "playabilityStatus": {"status": "OK"},
            "videoDetails": {"title": "Test; }; Video", "author": "Creator", "lengthSeconds": "42"},
            "streamingData": {"adaptiveFormats": [{"height": 2160, "mimeType": "video/mp4"}]},
        }
        html = f"<html><script>var ytInitialPlayerResponse = {json.dumps(payload)};</script></html>"
        parsed = _extract_player_response(html)
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["videoDetails"]["title"], "Test; }; Video")
        self.assertEqual(parsed["streamingData"]["adaptiveFormats"][0]["height"], 2160)


if __name__ == "__main__":
    unittest.main()

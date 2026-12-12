import unittest

from engine.media_extractor import MediaExtractor
from engine.media_tools import DEFAULT_MEDIA_SETTINGS, media_capabilities, normalize_media_options


_SAMPLE_INFO = {
    "title": "Sample: Video/Test?",
    "uploader": "Creator",
    "duration": 180,
    "thumbnail": "https://img.example/thumb.jpg",
    "extractor": "youtube",
    "ext": "webm",
    "formats": [
        {
            "format_id": "140",
            "ext": "m4a",
            "url": "https://cdn.example/audio.m4a",
            "vcodec": "none",
            "acodec": "mp4a.40.2",
            "abr": 128,
            "filesize": 2_000_000,
            "protocol": "https",
        },
        {
            "format_id": "251",
            "ext": "webm",
            "url": "https://cdn.example/audio.webm",
            "vcodec": "none",
            "acodec": "opus",
            "abr": 160,
            "filesize": 2_500_000,
            "protocol": "https",
        },
        {
            "format_id": "18",
            "ext": "mp4",
            "url": "https://cdn.example/360p.mp4",
            "height": 360,
            "fps": 30,
            "vcodec": "avc1.42001E",
            "acodec": "mp4a.40.2",
            "tbr": 500,
            "filesize": 10_000_000,
            "protocol": "https",
        },
        {
            "format_id": "137",
            "ext": "mp4",
            "url": "https://cdn.example/1080p.mp4",
            "height": 1080,
            "fps": 30,
            "vcodec": "avc1.640028",
            "acodec": "none",
            "tbr": 3500,
            "filesize": 50_000_000,
            "protocol": "https",
        },
        {
            "format_id": "313",
            "ext": "webm",
            "url": "https://cdn.example/2160p.webm",
            "height": 2160,
            "fps": 60,
            "vcodec": "vp9",
            "acodec": "none",
            "tbr": 12000,
            "filesize": 180_000_000,
            "protocol": "https",
        },
    ],
}


class TestMediaExtractorOptions(unittest.TestCase):
    def setUp(self):
        self.extractor = MediaExtractor()

    def test_defaults_pick_best_dash_pair_when_ffmpeg_available(self):
        opts = normalize_media_options(None)
        res = self.extractor._build_extraction_result(
            "https://www.youtube.com/watch?v=test",
            _SAMPLE_INFO,
            select_format="best",
            opts=opts,
            ffmpeg_available=True,
        )
        items = res["resolved_items"]
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].metadata["format_id"], "313")
        self.assertEqual(items[1].metadata["format_id"], "251")
        self.assertEqual(items[0].postprocess, {})
        self.assertEqual(items[1].postprocess, {})
        self.assertEqual(items[0].metadata["media_mux"]["type"], "media_mux")
        self.assertEqual(items[0].metadata["media_mux"]["output_name"], "Sample Video Test.webm")

    def test_mp4_container_prefers_h264_and_aac_with_resolution_cap(self):
        opts = normalize_media_options({"mediaMaxResolution": "1080", "mediaContainer": "mp4"})
        res = self.extractor._build_extraction_result(
            "https://www.youtube.com/watch?v=test",
            _SAMPLE_INFO,
            select_format="best",
            opts=opts,
            ffmpeg_available=True,
        )
        items = res["resolved_items"]
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].metadata["format_id"], "137")
        self.assertEqual(items[1].metadata["format_id"], "140")
        self.assertEqual(items[0].postprocess, {})
        self.assertEqual(items[0].metadata["media_mux"]["output_name"], "Sample Video Test.mp4")

    def test_without_ffmpeg_falls_back_to_progressive_stream(self):
        opts = normalize_media_options(DEFAULT_MEDIA_SETTINGS)
        res = self.extractor._build_extraction_result(
            "https://www.youtube.com/watch?v=test",
            _SAMPLE_INFO,
            select_format="best",
            opts=opts,
            ffmpeg_available=False,
        )
        items = res["resolved_items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].metadata["format_id"], "18")
        self.assertEqual(items[0].display_name, "Sample Video Test.mp4")
        self.assertEqual(items[0].postprocess, {})

    def test_audio_only_best_has_no_transcode(self):
        opts = normalize_media_options({"mediaMode": "audio_only", "mediaAudioFormat": "best"})
        res = self.extractor._build_extraction_result(
            "https://www.youtube.com/watch?v=test",
            _SAMPLE_INFO,
            select_format="best",
            opts=opts,
            ffmpeg_available=True,
        )
        items = res["resolved_items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].metadata["format_id"], "251")
        self.assertEqual(items[0].display_name, "Sample Video Test.webm")
        self.assertEqual(items[0].postprocess, {})

    def test_audio_only_mp3_schedules_ffmpeg_convert(self):
        opts = normalize_media_options({"mediaMode": "audio_only", "mediaAudioFormat": "mp3", "mediaAudioBitrate": "320"})
        res = self.extractor._build_extraction_result(
            "https://www.youtube.com/watch?v=test",
            _SAMPLE_INFO,
            select_format="best",
            opts=opts,
            ffmpeg_available=True,
        )
        items = res["resolved_items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].postprocess, {})
        self.assertEqual(items[0].metadata["media_mux"]["action"], "audio_convert")
        self.assertEqual(items[0].metadata["media_mux"]["audio_format"], "mp3")
        self.assertEqual(items[0].metadata["media_mux"]["audio_bitrate"], "320")
        self.assertEqual(items[0].metadata["media_mux"]["output_name"], "Sample Video Test.mp3")

    def test_capabilities_structure(self):
        caps = media_capabilities()
        self.assertIn("ytdlp_available", caps)
        self.assertIn("ffmpeg_available", caps)
        self.assertIn("supports_dash_mux", caps)

    def test_client_challenge_detection_and_cookie_injection(self):
        import types
        import http.cookiejar
        from engine.media_extractor import is_client_challenge_error, _inject_cookies_into_ydl
        self.assertTrue(is_client_challenge_error("ERROR: [Bandcamp] akkadian-love: Got client challenge webpage response"))
        self.assertFalse(is_client_challenge_error("ERROR: Video unavailable"))

        dummy_ydl = types.SimpleNamespace(cookiejar=http.cookiejar.CookieJar())
        _inject_cookies_into_ydl(dummy_ydl, "https://activemirror.bandcamp.com/track/akkadian-love", {"clearance": "abc123"})
        cookies = list(dummy_ydl.cookiejar)
        self.assertEqual(len(cookies), 1)
        self.assertEqual((cookies[0].name, cookies[0].value, cookies[0].domain), ("clearance", "abc123", "activemirror.bandcamp.com"))

    def test_resolve_chain_raises_needs_captcha_on_ytdlp_client_challenge(self):
        from pathlib import Path
        from unittest.mock import patch
        from engine.errors import NeedsCaptcha
        from engine.plugins import PluginRegistry

        mgr = PluginRegistry([Path(__file__).resolve().parents[1] / "plugins"])
        captured = {}

        def fake_extract(url, **kwargs):
            captured["cookies"] = kwargs.get("cookies")
            captured["user_agent"] = kwargs.get("user_agent")
            mgr._media_extractor.last_error = "ERROR: [Bandcamp] akkadian-love: Got client challenge webpage response with chrome-142:macos-26"
            return None

        with patch("engine.media_extractor.MediaExtractor.can_handle", return_value=True), \
             patch("engine.media_extractor.MediaExtractor.extract", side_effect=fake_extract):
            with self.assertRaises(NeedsCaptcha) as ctx:
                mgr.resolve_chain(
                    "https://activemirror.bandcamp.com/track/akkadian-love",
                    secrets={"cookies": {"fs_ch": "ok"}, "user_agent": "TestUA/1.0"},
                )
        self.assertEqual(ctx.exception.captcha_type, "browser_session")
        self.assertEqual(captured["cookies"], {"fs_ch": "ok"})
        self.assertEqual(captured["user_agent"], "TestUA/1.0")

    def test_normalize_media_options_preserves_track_metadata_for_album_subfolders(self):
        from engine.media_tools import normalize_media_options
        normalized = normalize_media_options(
            {
                "mediaMode": "audio_only",
                "mediaFormatId": "m4a-128",
                "trackMetadata": {
                    "album": "C-1",
                    "album_artist": "lucybedroque",
                    "track_number": 3,
                    "track_total": 12,
                },
            }
        )
        self.assertEqual(normalized["mediaMode"], "audio_only")
        self.assertEqual(normalized["mediaFormatId"], "m4a-128")
        self.assertEqual(normalized["trackMetadata"]["album"], "C-1")
        self.assertEqual(normalized["trackMetadata"]["album_artist"], "lucybedroque")
        self.assertEqual(normalized["trackMetadata"]["track_number"], 3)

        extractor = MediaExtractor()
        sc_res = extractor._build_extraction_result(
            "https://soundcloud.com/lucybedroque/track-3",
            {
                "title": "Track Three",
                "uploader": "lucybedroque",
                "extractor": "soundcloud",
                "formats": [
                    {"format_id": "m4a-128", "ext": "m4a", "vcodec": "none", "acodec": "aac", "url": "https://cdn.example/t3.m4a", "abr": 128}
                ],
            },
            select_format="best",
            opts=normalized,
            ffmpeg_available=False,
            track_metadata=normalized.get("trackMetadata"),
        )
        self.assertIsNotNone(sc_res)
        self.assertEqual(sc_res["resolved_items"][0].relative_path, "lucybedroque/C-1")

        yt_opts = normalize_media_options(
            {
                "trackMetadata": {
                    "album": "Rust Tutorials",
                    "album_artist": "Systems Channel",
                    "track_number": 1,
                    "track_total": 5,
                }
            }
        )
        yt_res = extractor._build_extraction_result(
            "https://www.youtube.com/watch?v=abc123",
            {
                "title": "Episode One",
                "uploader": "Systems Channel",
                "extractor": "youtube",
                "formats": [
                    {"format_id": "18", "ext": "mp4", "vcodec": "avc1", "acodec": "mp4a", "height": 360, "url": "https://cdn.example/ep1.mp4"}
                ],
            },
            select_format="best",
            opts=yt_opts,
            ffmpeg_available=False,
            track_metadata=yt_opts.get("trackMetadata"),
        )
        self.assertIsNotNone(yt_res)
        self.assertEqual(yt_res["resolved_items"][0].relative_path, "Systems Channel/Rust Tutorials")


if __name__ == "__main__":
    unittest.main()

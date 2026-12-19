"""Unit tests for modular debrid unlockers and media helper lifecycle utilities."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from engine.debrid import (
    DebridError,
    create_unlocker,
    mask_direct_url,
    validate_auth_url,
)
from engine.media_helpers_policy import (
    build_clip_args,
    build_cover_art_args,
    is_stale_extractor_error,
    rollback_helper_from_backup,
    swap_helper_with_backup,
)


class DebridAndMediaHelpersTests(unittest.TestCase):
    def test_debrid_masking_auth_validation_and_parsers(self) -> None:
        self.assertEqual(
            mask_direct_url("https://nyc1.download.real-debrid.com/d/SECRETTOKEN/file.mkv"),
            "https://nyc1.download.real-debrid.com/***",
        )
        self.assertEqual(
            validate_auth_url("https://real-debrid.com/device", {"real-debrid.com"}),
            "https://real-debrid.com/device",
        )
        with self.assertRaises(DebridError):
            validate_auth_url("http://real-debrid.com/device", {"real-debrid.com"})
        with self.assertRaises(DebridError):
            validate_auth_url("https://evil.example/phish", {"real-debrid.com"})

        rd = create_unlocker("real-debrid").parse_response({
            "download": "https://cdn.rd.example/d/tok/video.mp4",
            "filename": "video.mp4",
            "filesize": 1234,
        })
        self.assertEqual(rd.filename, "video.mp4")
        self.assertEqual(rd.size, 1234)

        ad = create_unlocker("alldebrid").parse_response({
            "status": "success",
            "data": {"link": "https://cdn.ad.example/file.zip", "filename": "file.zip", "filesize": 99},
        })
        self.assertEqual(ad.filename, "file.zip")

        tb = create_unlocker("torbox").parse_response({
            "success": True,
            "data": "https://cdn.tb.example/out.bin",
        })
        self.assertEqual(tb.direct_url, "https://cdn.tb.example/out.bin")

    def test_helper_swap_rollback_stale_detection_and_clip_args(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            active = Path(tmp) / "yt-dlp.exe"
            cand = Path(tmp) / "yt-dlp.new"
            active.write_bytes(b"v1")
            cand.write_bytes(b"v2")
            prev = swap_helper_with_backup(active, cand)
            self.assertEqual(active.read_bytes(), b"v2")
            self.assertEqual(prev.read_bytes(), b"v1")
            self.assertTrue(rollback_helper_from_backup(active))
            self.assertEqual(active.read_bytes(), b"v1")

        self.assertTrue(is_stale_extractor_error("ERROR: Unable to extract video data"))
        self.assertFalse(is_stale_extractor_error("disk full"))
        self.assertEqual(build_clip_args("1:30", "4:10"), ["--download-sections", "*1:30-4:10"])
        self.assertIn("--force-keyframes-at-cuts", build_clip_args("1:30", "4:10", exact=True))
        with self.assertRaises(ValueError):
            build_clip_args("5:00", "2:00")
        self.assertIsNone(build_cover_art_args("ffmpeg", Path("a.webm"), Path("c.jpg"), Path("o.webm")))
        self.assertIsNotNone(build_cover_art_args("ffmpeg", Path("a.m4a"), Path("c.jpg"), Path("o.m4a")))


if __name__ == "__main__":
    unittest.main()

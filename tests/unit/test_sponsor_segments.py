"""Sponsor segments are cut out losslessly, and any failure keeps the whole video."""
from __future__ import annotations

import re
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from yt_dlp.postprocessor.sponsorblock import SponsorBlockPP

from engine import sponsor_segments
from engine.media_tools import find_ffmpeg, normalize_media_options

FFMPEG = find_ffmpeg("")
INFO = {"id": "abc", "extractor_key": "Youtube", "duration": 100}


def _chapter(start: float, end: float, kind: str = "skip") -> dict:
    return {"start_time": start, "end_time": end, "type": kind}


class LookupTests(unittest.TestCase):
    def ranges(self, *chapters: dict, info: dict = INFO) -> list:
        with mock.patch.object(SponsorBlockPP, "run", lambda _self, data: ([], {**data, "sponsorblock_chapters": list(chapters)})):
            return sponsor_segments.sponsor_ranges(info)

    def test_segments_are_sorted_and_merged(self) -> None:
        self.assertEqual(self.ranges(_chapter(50, 60), _chapter(5, 10), _chapter(8, 12), _chapter(1, 2, "poi")), [[5, 12], [50, 60]])

    def test_nothing_to_cut(self) -> None:
        self.assertEqual(self.ranges(), [])
        self.assertEqual(self.ranges(_chapter(0, 100)), [])
        self.assertEqual(self.ranges(_chapter(1, 2), info={**INFO, "extractor_key": "Vimeo"}), [])

    def test_lookup_failure_keeps_the_video(self) -> None:
        with mock.patch.object(SponsorBlockPP, "run", side_effect=OSError("offline")):
            self.assertEqual(sponsor_segments.sponsor_ranges(INFO), [])

    def test_off_by_default(self) -> None:
        self.assertFalse(normalize_media_options(None)["mediaSkipSponsors"])
        self.assertTrue(normalize_media_options({"mediaSkipSponsors": True})["mediaSkipSponsors"])


@unittest.skipUnless(FFMPEG, "FFmpeg is not installed")
class CutTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def video(self, name: str) -> Path:
        path = self.folder / name
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x90:rate=10:duration=20",
                        "-f", "lavfi", "-i", "sine=duration=20", "-g", "10", "-shortest", str(path)], check=True)
        return path

    def seconds(self, path: Path) -> float:
        text = subprocess.run([FFMPEG, "-i", str(path)], capture_output=True, text=True).stderr
        hours, minutes, seconds = re.search(r"Duration: (\d+):(\d+):([\d.]+)", text).groups()
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)

    def test_ranges_are_removed(self) -> None:
        for name in ("it's a [test] ü.mp4", "plain.mkv"):
            with self.subTest(name=name):
                path = self.video(name)
                self.assertTrue(sponsor_segments.cut_ranges(path, [[0, 3], [8, 13]], 20, FFMPEG))
                # Cuts start at a key frame, so a little sponsor may stay but wanted video never goes.
                self.assertGreater(self.seconds(path), 11.7)
                self.assertLess(self.seconds(path), 14)
                subprocess.run([FFMPEG, "-v", "error", "-xerror", "-i", str(path), "-f", "null", "-"], check=True)
                self.assertEqual([p.name for p in self.folder.iterdir()], [name])
                path.unlink()

    def test_a_failed_cut_keeps_the_original(self) -> None:
        path = self.folder / "broken.mp4"
        path.write_bytes(b"not a video")
        self.assertFalse(sponsor_segments.cut_ranges(path, [[1, 2]], 20, FFMPEG))
        self.assertEqual(path.read_bytes(), b"not a video")
        self.assertEqual(len(list(self.folder.iterdir())), 1)


if __name__ == "__main__":
    unittest.main()

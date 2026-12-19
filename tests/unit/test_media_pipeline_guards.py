"""Unit tests for Batch B media pipeline guards (gzip/deflate, 404 skip, faststart, estimate)."""
from __future__ import annotations

import gzip
import io
import tempfile
import unittest
import urllib.error
import zlib
from pathlib import Path
from unittest import mock

from engine.media_pipeline import MediaAssembler, _decompress_if_encoded, estimate_media_bytes
from engine.models import MediaPlan, MediaSegment


class _FakeResponse:
    def __init__(self, body: bytes, headers: dict[str, str] | None = None) -> None:
        self._body = body
        self.headers = headers or {}

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class MediaPipelineGuardTests(unittest.TestCase):
    def test_decompress_gzip_and_deflate(self) -> None:
        key = b"0123456789abcdef"
        self.assertEqual(_decompress_if_encoded(gzip.compress(key), "gzip"), key)
        self.assertEqual(_decompress_if_encoded(zlib.compress(key), "deflate"), key)
        self.assertEqual(_decompress_if_encoded(zlib.compress(key)[2:-4], "deflate"), key)
        self.assertEqual(_decompress_if_encoded(key, "identity"), key)
        self.assertEqual(_decompress_if_encoded(key, None), key)

    def test_estimate_media_bytes_rejects_negative_and_invalid(self) -> None:
        self.assertIsNone(estimate_media_bytes(-1000, 60))
        self.assertIsNone(estimate_media_bytes(1000, 0))
        self.assertIsNone(estimate_media_bytes("bad", 60))
        self.assertEqual(estimate_media_bytes(8_000_000, 10), 10_000_000)

    def test_isolated_404_skipped_but_first_segment_and_run_fail(self) -> None:
        segs = [
            MediaSegment(0, "https://cdn.example/s0.ts"),
            MediaSegment(1, "https://cdn.example/s1.ts"),
            MediaSegment(2, "https://cdn.example/s2.ts"),
        ]
        plan = MediaPlan("hls", "https://cdn.example/p.m3u8", segments=segs, variants=[], encrypted=False)

        def fake_open(req, timeout=30):
            if req.full_url.endswith("s1.ts"):
                raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b""))
            return _FakeResponse(gzip.compress(b"OK"), {"Content-Encoding": "gzip"})

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out.ts"
            with mock.patch("engine.media_pipeline.route_http.urlopen", side_effect=fake_open):
                res = MediaAssembler(retries=0).assemble(plan, out)
            self.assertEqual(res["skipped_segments"], [1])
            self.assertEqual(res["completed"], 2)
            self.assertEqual(out.read_bytes(), b"OKOK")

        # Segment 0 returning 404 must hard-fail immediately.
        def fail_first(req, timeout=30):
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, io.BytesIO(b""))

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out2.ts"
            with mock.patch("engine.media_pipeline.route_http.urlopen", side_effect=fail_first):
                with self.assertRaises(urllib.error.HTTPError):
                    MediaAssembler(retries=0).assemble(plan, out)

    def test_remux_adds_faststart_for_mp4(self) -> None:
        with mock.patch("engine.media_pipeline.run_subprocess") as run:
            MediaAssembler._remux("ffmpeg", Path("video.ts"), "mp4")
        argv = run.call_args[0][0]
        self.assertIn("-movflags", argv)
        self.assertIn("+faststart", argv)


if __name__ == "__main__":
    unittest.main()

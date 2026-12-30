"""A link to a stream's playlist becomes one video file, and its qualities can be listed first."""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from unittest import mock

from engine.media_tools import find_ffmpeg
from engine.platform import run_subprocess
from engine.service import EngineService

PACKET = b"\x47\x1f\xff\x10" + b"\xff" * 184
FILES = {
    "/film.m3u8": b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360\nlow.m3u8\n"
                  b"#EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=1920x1080\nhigh.m3u8\n",
    "/low.m3u8": b"#EXTM3U\n#EXTINF:4,\nlow-1.ts\n#EXTINF:4,\nlow-2.ts\n#EXT-X-ENDLIST\n",
    "/high.m3u8": b"#EXTM3U\n#EXTINF:4,\nhigh-1.ts\n#EXT-X-ENDLIST\n",
    "/low-1.ts": PACKET * 10, "/low-2.ts": PACKET * 20, "/high-1.ts": PACKET * 90,
}


class Site(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        body = FILES.get(self.path)
        self.send_response(200 if body else 404)
        self.send_header("Content-Length", str(len(body or b"")))
        self.end_headers()
        self.wfile.write(body or b"")

    def log_message(self, *_args) -> None:
        pass


class StreamManifestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.files = Path(folder.name) / "files"
        self.files.mkdir()
        self.service = EngineService(Path(folder.name) / "data")
        self.addCleanup(self.service.close)

    def test_every_quality_can_be_chosen(self) -> None:
        plan = self.service.dispatch("media_plan", {"url": f"{self.base}/film.m3u8"})
        self.assertEqual([v["url"] for v in plan["variants"]], [f"{self.base}/low.m3u8", f"{self.base}/high.m3u8"])
        self.assertEqual(plan["selected_variant"]["url"], f"{self.base}/high.m3u8")
        self.assertEqual(len(plan["segments"]), 1)

    def download(self, name: str) -> dict:
        task = self.service.dispatch("add_task", {"url": f"{self.base}/{name}", "destination": str(self.files), "display_name": f"film{Path(name).suffix}"})
        self.service.dispatch("download_task", {"id": task["id"]})
        deadline = time.monotonic() + 20
        while (last := self.service.dispatch("task_status", {"id": task["id"]}))["state"] not in {"completed", "failed"}:
            self.assertLess(time.monotonic(), deadline, last)
            time.sleep(0.1)
        self.assertEqual(last["state"], "completed", last["error"])
        return last

    def test_without_ffmpeg_the_parts_are_joined(self) -> None:
        with mock.patch("engine.media_tools.find_ffmpeg", return_value=None):
            self.assertEqual(self.download("low.m3u8")["display_name"], "film.ts")
        self.assertEqual((self.files / "film.ts").read_bytes(), PACKET * 30)

    @unittest.skipUnless(find_ffmpeg(), "FFmpeg is not installed")
    def test_with_ffmpeg_every_kind_of_playlist_becomes_an_mp4(self) -> None:
        with tempfile.TemporaryDirectory() as made:
            for kind, name in (("hls", "real.m3u8"), ("dash", "real.mpd")):
                run_subprocess([find_ffmpeg(), "-nostdin", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=duration=2:size=160x120:rate=15",
                                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-f", kind, *(["-hls_list_size", "0"] if kind == "hls" else []), name],
                               check=True, cwd=made)
            FILES.update({f"/{path.name}": path.read_bytes() for path in Path(made).iterdir()})
        for name in ("real.m3u8", "real.mpd"):
            with self.subTest(name):
                self.download(name)
                video = self.files / "film.mp4"
                self.assertEqual(video.read_bytes()[4:8], b"ftyp")
                video.unlink()


if __name__ == "__main__":
    unittest.main()

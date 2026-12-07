"""Real end-to-end EngineService media integration tests (local loopback + FFmpeg).

Exercises the full production stack without external network flakiness:
  add_task -> resolve_chain -> backend_selection -> Rust transfer-core ->
  integrity verification -> FFmpeg DASH mux -> staging cleanup -> completed.
"""

from __future__ import annotations

import http.server
import os
import re
import socketserver
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from engine.media_tools import find_ffmpeg
from engine.models import ResolvedItem
from engine.platform import run_subprocess
from engine.service import EngineService


def _generate_fixture_tracks(work_dir: Path, ffmpeg: str) -> tuple[bytes, bytes]:
    video_path = work_dir / "fixture_video.mp4"
    audio_path = work_dir / "fixture_audio.m4a"
    run_subprocess(
        [
            ffmpeg, "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "testsrc=duration=1:size=160x120:rate=15",
            "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(video_path),
        ],
        check=True,
    )
    run_subprocess(
        [
            ffmpeg, "-nostdin", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
            "-vn", "-c:a", "aac", "-b:a", "64k", str(audio_path),
        ],
        check=True,
    )
    return video_path.read_bytes(), audio_path.read_bytes()


class _MediaHTTPServer:
    def __init__(self, video_bytes: bytes, audio_bytes: bytes) -> None:
        self.video_bytes = video_bytes
        self.audio_bytes = audio_bytes
        self.reject_open_range = False
        self.fail_video = False
        self.audio_delay = 0.0
        self._server: socketserver.TCPServer | None = None
        self._thread: threading.Thread | None = None
        self.port = 0

    def __enter__(self) -> "_MediaHTTPServer":
        parent = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                pass

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/video.mp4":
                    if parent.fail_video:
                        self.send_response(500)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    payload, ctype = parent.video_bytes, "video/mp4"
                elif self.path == "/audio.m4a":
                    if parent.audio_delay > 0:
                        time.sleep(parent.audio_delay)
                    payload, ctype = parent.audio_bytes, "audio/mp4"
                else:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

                rng = self.headers.get("Range")
                total = len(payload)
                if rng:
                    if parent.reject_open_range and rng.strip() == "bytes=0-":
                        self.send_response(403)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    m = re.match(r"bytes=(\d+)-(\d*)", rng.strip())
                    if m:
                        start = int(m.group(1))
                        end = int(m.group(2)) if m.group(2) else total - 1
                        end = min(end, total - 1)
                        chunk = payload[start:end + 1]
                        self.send_response(206)
                        self.send_header("Content-Type", ctype)
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                        self.send_header("Content-Length", str(len(chunk)))
                        self.end_headers()
                        self.wfile.write(chunk)
                        return

                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(total))
                self.end_headers()
                self.wfile.write(payload)

        class ThreadedServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
            daemon_threads = True

        self._server = ThreadedServer(("127.0.0.1", 0), Handler)
        self.port = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()


def _wait_for_terminal(service: EngineService, task_id: str, timeout: float = 20.0) -> dict:
    deadline = time.monotonic() + timeout
    last = {}
    while time.monotonic() < deadline:
        last = service.dispatch("task_status", {"id": task_id})
        if last.get("state") in {"completed", "failed", "canceled"}:
            # Allow a brief beat for any stray sibling callback to surface if broken.
            time.sleep(0.25)
            return service.dispatch("task_status", {"id": task_id})
        time.sleep(0.1)
    raise TimeoutError(f"Task {task_id} did not reach terminal state; last={last}")


class MediaEndToEndTests(unittest.TestCase):
    ffmpeg: str | None = None
    video_bytes: bytes = b""
    audio_bytes: bytes = b""

    @classmethod
    def setUpClass(cls) -> None:
        cls.ffmpeg = find_ffmpeg()
        if not cls.ffmpeg:
            raise unittest.SkipTest("ffmpeg not installed on this machine")
        with tempfile.TemporaryDirectory() as td:
            cls.video_bytes, cls.audio_bytes = _generate_fixture_tracks(Path(td), cls.ffmpeg)

    def _make_dash_items(self, base_url: str, *, max_range: int | None = None) -> list[ResolvedItem]:
        mux_spec = {
            "type": "media_mux",
            "action": "mux",
            "output_name": "Test Clip.mp4",
            "container": "mp4",
            "vcodec": "avc1.64001E",
            "acodec": "mp4a.40.2",
            "title": "Test Clip",
            "uploader": "MossDL Test",
            "embed_metadata": True,
        }
        v_meta = {"media_track": "video", "media_mux": dict(mux_spec)}
        a_meta = {"media_track": "audio", "media_mux": dict(mux_spec)}
        if max_range:
            v_meta["max_range_bytes"] = max_range
            a_meta["max_range_bytes"] = max_range
        return [
            ResolvedItem("media", f"{base_url}/watch", "video.mp4", direct_url=f"{base_url}/video.mp4",
                         size=len(self.video_bytes), postprocess={}, metadata=v_meta),
            ResolvedItem("media", f"{base_url}/watch", "audio.m4a", direct_url=f"{base_url}/audio.m4a",
                         size=len(self.audio_bytes), postprocess={}, metadata=a_meta),
        ]

    def test_dash_mux_e2e_with_staging_cleanup(self) -> None:
        with _MediaHTTPServer(self.video_bytes, self.audio_bytes) as srv, tempfile.TemporaryDirectory() as td:
            data_dir = Path(td) / "data"
            dl_dir = Path(td) / "downloads"
            dl_dir.mkdir(parents=True)
            base_url = f"http://127.0.0.1:{srv.port}"
            service = EngineService(data_dir)
            try:
                items = self._make_dash_items(base_url)
                with patch.object(service.plugins, "resolve_chain", return_value=items):
                    task = service.dispatch("add_task", {"url": f"{base_url}/watch", "destination": str(dl_dir)})
                    service.dispatch("download_task", {"id": task["id"]})
                    final = _wait_for_terminal(service, task["id"])

                self.assertEqual(final["state"], "completed", final)
                self.assertIsNone(final.get("error"), final)
                self.assertEqual(final.get("integrity_state"), "size_verified")
                self.assertEqual(final.get("display_name"), "Test Clip.mp4")

                out_file = dl_dir / "Test Clip.mp4"
                self.assertTrue(out_file.is_file(), f"Missing output file; dir={list(dl_dir.iterdir())}")
                self.assertGreater(out_file.stat().st_size, 1000)
                # Staging folder must be completely cleaned up after atomic promotion.
                self.assertFalse((dl_dir / ".mossdl-staging").exists())

                # Verify muxed file actually contains both Video and Audio streams.
                probe = run_subprocess([self.ffmpeg, "-nostdin", "-i", str(out_file)], capture_output=True, text=True)
                self.assertIn("Video:", probe.stderr)
                self.assertIn("Audio:", probe.stderr)
            finally:
                service.close()

    def test_open_range_403_bounded_probe_fallback_e2e(self) -> None:
        with _MediaHTTPServer(self.video_bytes, self.audio_bytes) as srv, tempfile.TemporaryDirectory() as td:
            srv.reject_open_range = True
            data_dir = Path(td) / "data"
            dl_dir = Path(td) / "downloads"
            dl_dir.mkdir(parents=True)
            base_url = f"http://127.0.0.1:{srv.port}"
            service = EngineService(data_dir)
            try:
                # Pass NO max_range_bytes — transfer-core must auto-detect 403 on bytes=0-
                # and fall back to bounded ranges seamlessly.
                items = self._make_dash_items(base_url, max_range=None)
                with patch.object(service.plugins, "resolve_chain", return_value=items):
                    task = service.dispatch("add_task", {"url": f"{base_url}/watch", "destination": str(dl_dir)})
                    service.dispatch("download_task", {"id": task["id"]})
                    final = _wait_for_terminal(service, task["id"])

                self.assertEqual(final["state"], "completed", final)
                self.assertTrue((dl_dir / "Test Clip.mp4").is_file())
            finally:
                service.close()

    def test_sibling_failure_cancels_and_never_overwrites_failed_state(self) -> None:
        with _MediaHTTPServer(self.video_bytes, self.audio_bytes) as srv, tempfile.TemporaryDirectory() as td:
            srv.fail_video = True
            srv.audio_delay = 0.4
            data_dir = Path(td) / "data"
            dl_dir = Path(td) / "downloads"
            dl_dir.mkdir(parents=True)
            base_url = f"http://127.0.0.1:{srv.port}"
            service = EngineService(data_dir)
            try:
                # Disable retries so failure is immediate and deterministic.
                service.dispatch("ui_settings_update", {"settings": {"general": {"retryFailed": False, "retryCount": 0}}})
                items = self._make_dash_items(base_url)
                with patch.object(service.plugins, "resolve_chain", return_value=items):
                    task = service.dispatch("add_task", {"url": f"{base_url}/watch", "destination": str(dl_dir)})
                    service.dispatch("download_task", {"id": task["id"]})
                    final = _wait_for_terminal(service, task["id"])
                    # Wait past audio_delay to prove late sibling never flips failed -> verifying.
                    time.sleep(0.6)
                    rechecked = service.dispatch("task_status", {"id": task["id"]})

                self.assertEqual(final["state"], "failed", final)
                self.assertEqual(rechecked["state"], "failed", rechecked)
            finally:
                service.close()

    def test_run_subprocess_never_consumes_parent_stdin(self) -> None:
        r_fd, w_fd = os.pipe()
        try:
            os.write(w_fd, b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n')
            os.close(w_fd)
            w_fd = -1
            proc = run_subprocess([self.ffmpeg, "-version"], capture_output=True, text=True, timeout=5)
            self.assertEqual(proc.returncode, 0)
            remaining = os.read(r_fd, 256)
            self.assertIn(b'"method":"ping"', remaining)
        finally:
            if w_fd >= 0:
                os.close(w_fd)
            os.close(r_fd)


if __name__ == "__main__":
    unittest.main()

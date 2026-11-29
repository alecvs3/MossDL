"""The core's first request is the payload: no HEAD or 1-byte probe before data."""
from __future__ import annotations

import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from engine.models import ResolvedItem
from engine.rust_backend import RustTransferBackend, find_transfer_core

FIXTURE = bytes(range(256)) * 4096  # 1 MiB


class _Handler(BaseHTTPRequestHandler):
    """Serves FIXTURE and records every request's method and Range header."""

    seen: list[tuple[str, str, str | None]] = []
    lock = threading.Lock()

    def _record(self) -> None:
        with _Handler.lock:
            _Handler.seen.append((self.command, self.path, self.headers.get("Range")))

    def do_HEAD(self):  # noqa: N802 - BaseHTTPRequestHandler's spelling
        self._record()
        self.send_response(200)
        self.send_header("Content-Length", str(len(FIXTURE)))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()

    def do_GET(self):  # noqa: N802
        self._record()
        requested = self.headers.get("Range")
        honour_range = requested and not self.path.startswith("/no-ranges")
        if self.path.startswith("/flaky-ranges") and requested != "bytes=0-":
            # A pool node that ignores Range after the probe saw 206.
            honour_range = False
        start, end = 0, len(FIXTURE) - 1
        if honour_range:
            raw_start, _, raw_end = requested[6:].partition("-")
            start = int(raw_start or 0)
            end = int(raw_end) if raw_end else len(FIXTURE) - 1
        body = FIXTURE[start:end + 1]
        self.send_response(206 if honour_range else 200)
        self.send_header("Content-Length", str(len(body)))
        if honour_range:
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(FIXTURE)}")
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass  # a worker stopping at its segment end closes the socket early

    def log_message(self, *_args):
        pass


@unittest.skipIf(find_transfer_core() is None, "transfer-core binary is not built")
class ProbeStreamTests(unittest.TestCase):
    def setUp(self):
        _Handler.seen = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.daemon_threads = True
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def _download(self, path: str, *, size: int | None = len(FIXTURE), min_segment: int = 16 * 1024,
                  backend: RustTransferBackend | None = None) -> Path:
        backend = backend or RustTransferBackend(max_segments=4, min_segment_size=min_segment)
        url = self.base + path
        item = ResolvedItem("generic", url, Path(path).name, size=size, direct_url=url)
        self.root = TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        return Path(backend.download(item, self.root.name))

    def _requests(self, path: str) -> list[tuple[str, str | None]]:
        with _Handler.lock:
            return [(method, rng) for method, p, rng in _Handler.seen if p == path]

    def test_segmented_download_sends_no_probe_before_payload(self):
        backend = RustTransferBackend(max_segments=4, min_segment_size=16 * 1024)
        result = self._download("/ranged.bin", backend=backend)
        self.assertEqual(result.read_bytes(), FIXTURE)
        requests = self._requests("/ranged.bin")
        self.assertNotIn("HEAD", [method for method, _ in requests])
        self.assertNotIn("bytes=0-0", [rng for _, rng in requests])
        self.assertEqual([rng for _, rng in requests].count("bytes=0-"), 1)
        # The probe streams segment 0, so every request carries a segment.
        self.assertEqual(len(requests), backend.last_segments)

    def test_unknown_size_still_needs_one_request_for_a_small_file(self):
        result = self._download("/small.bin", size=None, min_segment=64 * 1024 * 1024)
        self.assertEqual(result.read_bytes(), FIXTURE)
        self.assertEqual(self._requests("/small.bin"), [("GET", "bytes=0-")])

    def test_host_that_ignores_ranges_is_served_by_the_probe_alone(self):
        result = self._download("/no-ranges.bin")
        self.assertEqual(result.read_bytes(), FIXTURE)
        self.assertEqual(self._requests("/no-ranges.bin"), [("GET", "bytes=0-")])

    def test_range_ignored_after_probe_falls_back_without_backoff(self):
        started = time.monotonic()
        result = self._download("/flaky-ranges.bin")
        self.assertEqual(result.read_bytes(), FIXTURE)
        # Backoff used to sleep 1 s and up per retry before the fallback.
        self.assertLess(time.monotonic() - started, 5.0)


if __name__ == "__main__":
    unittest.main()

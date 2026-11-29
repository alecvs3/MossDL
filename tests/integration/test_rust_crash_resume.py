"""A killed core leaves a journal that never claims bytes it did not write."""
from __future__ import annotations

import json
import random
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from engine import rust_session
from engine.errors import DownloadPaused
from engine.models import ResolvedItem
from engine.rust_backend import RustTransferBackend, find_transfer_core

# Non-repeating, so a byte written at the wrong offset cannot pass.
FIXTURE = random.Random(7).randbytes(48 * 1024 * 1024)
PIECE = 64 * 1024


class _Handler(BaseHTTPRequestHandler):
    """Range server paced at about 3 MB/s per connection."""

    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler's spelling
        start, end = 0, len(FIXTURE) - 1
        requested = self.headers.get("Range")
        if requested and requested.startswith("bytes="):
            raw_start, _, raw_end = requested[6:].partition("-")
            start = int(raw_start or 0)
            end = int(raw_end) if raw_end else len(FIXTURE) - 1
        self.send_response(206 if requested else 200)
        self.send_header("Content-Length", str(end + 1 - start))
        self.send_header("ETag", '"crash-fixture"')
        if requested:
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(FIXTURE)}")
        self.end_headers()
        try:
            for at in range(start, end + 1, PIECE):
                self.wfile.write(FIXTURE[at:min(at + PIECE, end + 1)])
                time.sleep(0.02)
        except OSError:
            pass  # the client went away: a kill, a pause or a segment end

    def log_message(self, *_args):
        pass


class _Control:
    def __init__(self) -> None:
        self.pause = threading.Event()
        self.cancel = threading.Event()


@unittest.skipIf(find_transfer_core() is None, "transfer-core binary is not built")
class CrashResumeTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.server.daemon_threads = True
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        url = f"http://127.0.0.1:{self.server.server_port}/big.bin"
        self.item = ResolvedItem("generic", url, "big.bin", size=len(FIXTURE), direct_url=url)
        self.backend = RustTransferBackend(max_segments=8, min_segment_size=1024 * 1024, max_retries=0)

    def _journaled(self, root: Path) -> list[tuple[int, int]]:
        journal = root / "big.bin.part.ranges.json"
        return [tuple(r) for r in json.loads(journal.read_text())["ranges"]] if journal.exists() else []

    def _assert_journal_is_true(self, root: Path) -> int:
        """Every journaled byte is on disk at its offset; returns the bytes claimed."""
        ranges = self._journaled(root)
        data = (root / "big.bin.part").read_bytes()
        for start, end in ranges:
            self.assertEqual(data[start:end], FIXTURE[start:end], f"journal claims {start}-{end}")
        return sum(end - start for start, end in ranges)

    def test_a_killed_core_resumes_from_a_truthful_journal(self):
        with TemporaryDirectory() as raw_root:
            root = Path(raw_root)
            failure: list[BaseException] = []

            def run():
                try:
                    self.backend.download(self.item, raw_root)
                except BaseException as exc:  # the kill surfaces here
                    failure.append(exc)

            worker = threading.Thread(target=run, daemon=True)
            worker.start()
            deadline = time.monotonic() + 20
            while not self._journaled(root) and time.monotonic() < deadline:
                time.sleep(0.05)
            time.sleep(0.5)  # kill between checkpoints, with batches in flight
            process = rust_session.session()._process
            self.assertIsNotNone(process)
            process.kill()
            process.wait(timeout=5)
            worker.join(10)
            self.assertTrue(failure, "the transfer finished before the kill")

            claimed = self._assert_journal_is_true(root)
            self.assertGreater(claimed, 0, "no checkpoint was taken before the kill")
            self.assertLess(claimed, len(FIXTURE))

            path = self.backend.download(self.item, raw_root)
            self.assertEqual(Path(path).read_bytes(), FIXTURE)

    def test_pause_journals_everything_received(self):
        control = _Control()
        with TemporaryDirectory() as raw_root:
            root = Path(raw_root)
            threading.Timer(1.5, control.pause.set).start()
            with self.assertRaises(DownloadPaused):
                self.backend.download(self.item, raw_root, control=control)
            claimed = self._assert_journal_is_true(root)
            # The pause save covers what had arrived, not just the last checkpoint.
            self.assertGreater(claimed, 4 * 1024 * 1024)
            path = self.backend.download(self.item, raw_root)
            self.assertEqual(Path(path).read_bytes(), FIXTURE)


if __name__ == "__main__":
    unittest.main()

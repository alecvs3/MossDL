"""The default range schedule against hosts that refuse, stall, drop and crawl."""
from __future__ import annotations

import json
import random
import sys
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, Thread, Timer

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from engine import rust_session
from engine.models import ResolvedItem
from engine.rust_backend import RustTransferBackend, find_transfer_core

MIB = 1024 * 1024
PAYLOAD = random.Random(11).randbytes(32 * MIB)
PIECE = 64 * 1024


class Origin(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.lock = Lock()
        self.active = self.peak = self.refused = 0
        self.ranges: list[tuple[int, int]] = []
        self.range_starts: list[tuple[int, int, float]] = []  # (seq, first, started)
        self.range_ends: list[tuple[int, int, float]] = []  # (seq, first, ended)
        self.refused_events: list[tuple[int, int]] = []  # (seq, first)
        self.rate = 4 * MIB          # per connection
        self.limit = None            # connections accepted at once
        self.fail_next = 0           # answer this many range requests with 500
        self.slow_starts: dict[int, float] = {}  # range start -> its rate, once
        self.drop_after = None       # hang up after this many bytes of a response
        self.recovered_peak = 0      # peak connections after the last refusal


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler's spelling
        origin: Origin = self.server
        first, _, last = self.headers["Range"].removeprefix("bytes=").partition("-")
        first, last = int(first), int(last) if last else len(PAYLOAD) - 1
        with origin.lock:
            seq = len(origin.ranges)
            origin.ranges.append((first, last))
            refuse = None
            if origin.limit is not None and origin.active >= origin.limit:
                refuse = 503
            elif origin.fail_next and first:
                origin.fail_next -= 1
                refuse = 500
            if refuse:
                origin.refused += 1
                origin.recovered_peak = 0
                origin.refused_events.append((seq, first))
            else:
                origin.active += 1
                origin.peak = max(origin.peak, origin.active)
                origin.recovered_peak = max(origin.recovered_peak, origin.active)
                origin.range_starts.append((seq, first, time.monotonic()))
            rate = origin.slow_starts.pop(first, origin.rate)
        if refuse:
            if refuse == 500:
                time.sleep(0.5)  # late enough that the other ranges are receiving
            self.send_response(refuse)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        try:
            self.send_response(206)
            self.send_header("Content-Length", str(last - first + 1))
            self.send_header("Content-Range", f"bytes {first}-{last}/{len(PAYLOAD)}")
            self.send_header("ETag", '"recovery-fixture"')
            self.end_headers()
            sent = 0
            for offset in range(first, last + 1, PIECE):
                if origin.drop_after is not None and sent >= origin.drop_after:
                    self.close_connection = True
                    self.connection.shutdown(2)
                    return
                body = PAYLOAD[offset:min(offset + PIECE, last + 1)]
                self.wfile.write(body)
                sent += len(body)
                time.sleep(len(body) / rate)
        except OSError:
            pass  # the sidecar closed a range it no longer needs
        finally:
            ended_at = time.monotonic()
            with origin.lock:
                origin.active -= 1
                origin.range_ends.append((seq, first, ended_at))

    def log_message(self, *_args):
        pass


@unittest.skipIf(find_transfer_core() is None, "transfer-core binary is not built")
class RustRecoveryTests(unittest.TestCase):
    def setUp(self):
        # Learned host caps and the speed cap live in the process.
        rust_session.session().close()
        rust_session.session()._stderr_tail.clear()
        self.server = Origin()
        thread = Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.root = TemporaryDirectory()
        self.addCleanup(self.root.cleanup)

    def backend(self, **options) -> RustTransferBackend:
        return RustTransferBackend(**{"max_segments": 8, "max_retries": 3, **options})

    def download(self, name="file.bin", backend=None) -> float:
        url = f"http://127.0.0.1:{self.server.server_port}/{name}"
        item = ResolvedItem("generic", url, name, size=len(PAYLOAD), direct_url=url)
        started = time.monotonic()
        path = (backend or self.backend()).download(item, self.root.name)
        elapsed = time.monotonic() - started
        self.assertEqual(sha256(Path(path).read_bytes()).digest(), sha256(PAYLOAD).digest())
        return elapsed

    def events(self, name: str) -> list[dict]:
        rows = (json.loads(line) for line in rust_session.session().stderr_tail().splitlines()
                if line.startswith('{"details":'))
        return [row["details"] for row in rows if row["event"] == name]

    def test_one_server_error_does_not_strand_the_rest_on_fewer_connections(self):
        self.server.fail_next = 1
        self.server.rate = MIB // 2
        elapsed = self.download()
        self.assertEqual(self.server.refused, 1)
        # The server may briefly count a connection that was just closed.
        late = [first for first, _ in self.server.ranges[8:]]
        self.assertTrue(late, "the refused range was never taken up by a new connection")
        # Compare actual range overlap instead of a fixed wall-clock ceiling so
        # loaded CI runners (e.g. macOS) do not flake when time.sleep overshoots.
        refused_seq, _ = self.server.refused_events[0]
        retry_starts = [s for seq, _, s in self.server.range_starts if seq >= 8]
        other_ends = [e for seq, _, e in self.server.range_ends if seq < 8 and seq != refused_seq]
        self.assertTrue(retry_starts, f"refused_seq={refused_seq} starts={len(self.server.range_starts)} late={late}")
        if other_ends:
            self.assertLess(
                min(retry_starts),
                min(other_ends),
                "the refused range waited for a whole other range to finish",
            )
        self.assertLess(elapsed, 45, "download stalled unexpectedly")

    def test_a_connection_limit_is_learned_and_the_next_file_respects_it(self):
        self.server.limit = 3
        self.server.rate = MIB
        self.download("first.bin")
        self.assertEqual(self.server.peak, 3)
        self.assertGreaterEqual(self.server.refused, 2)
        before = self.server.refused
        self.download("second.bin")
        self.assertLessEqual(self.server.refused - before, 1, "the second file rediscovered the limit")
        self.assertTrue(self.events("range_host_cap_applied"))

    def test_two_files_at_once_stay_within_a_learned_limit(self):
        self.server.limit = 4
        self.server.rate = 2 * MIB
        self.download("teacher.bin")
        before = self.server.refused
        with ThreadPoolExecutor(2) as pool:
            for job in [pool.submit(self.download, f"pair-{n}.bin") for n in range(2)]:
                job.result(timeout=120)
        self.assertEqual(self.server.peak, 4)
        self.assertLessEqual(self.server.refused - before, 3)

    def test_a_crawling_connection_is_replaced(self):
        # The second of eight ranges would take 64 s on its own connection.
        self.server.slow_starts = {len(PAYLOAD) // 8: 64 * 1024}
        self.server.rate = MIB // 2
        elapsed = self.download()
        self.assertLess(elapsed, 20)
        self.assertTrue(self.events("range_shed") or self.events("range_split"))

    def test_an_evenly_slow_host_sheds_nobody(self):
        self.server.rate = MIB // 2
        self.download()
        self.assertEqual(self.events("range_shed"), [])

    def test_a_flaky_link_outlasts_the_retry_count(self):
        # Each 4 MiB range needs eight responses; three retries used to fail it.
        self.server.drop_after = MIB // 2
        self.server.rate = 64 * MIB
        self.download()

    def test_small_files_do_not_open_connections_they_cannot_use(self):
        self.download()
        opened = len([r for r in self.server.ranges if r[1] - r[0] >= MIB - 1])
        self.assertGreaterEqual(opened, 8)
        for first, last in self.server.ranges:
            self.assertGreaterEqual(last - first + 1, MIB // 2, "a range too small to pay for itself")

    def test_the_speed_cap_is_a_total_and_can_be_raised_mid_transfer(self):
        self.server.rate = 64 * MIB
        capped = self.backend(bandwidth_rate=16 * MIB)
        started = time.monotonic()
        with ThreadPoolExecutor(2) as pool:
            for job in [pool.submit(self.download, f"capped-{n}.bin", capped) for n in range(2)]:
                job.result(timeout=60)
        total = time.monotonic() - started
        self.assertGreater(total, 3.2, "two files must share 16 MiB/s, not get it each")
        self.assertLess(total, 15)

        slow = self.backend(bandwidth_rate=MIB)
        Timer(1.5, lambda: setattr(slow, "bandwidth_rate", 0)).start()
        # Unraised at 1 MiB/s, 32 MiB would take 32s; < 24s decisively proves the cap lifted.
        self.assertLess(self.download("raised.bin", slow), 24)


if __name__ == "__main__":
    unittest.main()

"""Exercise the real sidecar against a paced localhost range origin."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import monotonic, sleep
from types import SimpleNamespace
import json
import unittest

from engine.errors import DownloadPaused
from engine.models import ResolvedItem
from engine.rust_backend import RustTransferBackend, find_transfer_core
from engine.rust_session import session, wait_for_result


MIB = 1024 * 1024
PAYLOAD = Random(40).randbytes(48 * MIB)
DIGEST = sha256(PAYLOAD).hexdigest()


class Origin(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.lock = Lock()
        self.active = 0
        self.peak = 0
        self.requests = 0
        self.overload = False
        self.normal_rate = 8.0
        self.overload_rate = 1.5
        self.shared_rate = None
        self.next_send = 0.0


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        first, _, last = self.headers["Range"].removeprefix("bytes=").partition("-")
        first = int(first)
        last = int(last) if last else len(PAYLOAD) - 1
        origin = self.server
        with origin.lock:
            origin.active += 1
            origin.peak = max(origin.peak, origin.active)
            origin.requests += 1
        try:
            sleep(0.040)
            self.send_response(206)
            self.send_header("Content-Length", str(last - first + 1))
            self.send_header("Content-Range", f"bytes {first}-{last}/{len(PAYLOAD)}")
            self.send_header("ETag", '"orchestrator-fixture"')
            self.end_headers()
            for offset in range(first, last + 1, 64 * 1024):
                with origin.lock:
                    rate = (origin.overload_rate
                            if origin.overload and origin.active >= 3
                            else origin.normal_rate)
                    delay = (64 * 1024) / (rate * MIB)
                    if origin.shared_rate:
                        now = monotonic()
                        origin.next_send = max(now, origin.next_send) + (64 * 1024) / (origin.shared_rate * MIB)
                        delay = max(delay, origin.next_send - now)
                sleep(delay)
                self.wfile.write(PAYLOAD[offset:min(offset + 64 * 1024, last + 1)])
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # The sidecar closes the open-ended probe at its assigned boundary.
            return
        finally:
            with origin.lock:
                origin.active -= 1

    def log_message(self, *_args):
        pass


@unittest.skipIf(find_transfer_core() is None, "transfer-core binary is not built")
class RustOrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.server = Origin()
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join, 2)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def transfer(self, root, name, mode="adaptive", ceiling=4, origin_limit=8):
        url = f"http://127.0.0.1:{self.server.server_port}/{name}"
        item = ResolvedItem("generic", url, name, direct_url=url, size=len(PAYLOAD),
                            checksum=f"sha256:{DIGEST}")
        backend = RustTransferBackend(max_segments=ceiling, min_segment_size=MIB,
                                      planner_mode=mode, planner_origin_limit=origin_limit)
        started = monotonic()
        path = backend.download(item, root)
        elapsed = monotonic() - started
        self.assertEqual(sha256(Path(path).read_bytes()).hexdigest(), DIGEST)
        return elapsed

    def test_adaptive_reassigns_ranges_when_four_connections_slow_the_origin(self):
        self.server.overload = True
        # Give each post-retirement range ample runway under CI scheduling jitter
        # while keeping the same 2.5x overload penalty (12 MiB/s vs 4.8 MiB/s).
        self.server.normal_rate = 6.0
        self.server.overload_rate = 1.2
        prior_ids = {
            row.get("transfer_id")
            for row in self._range_events()
            if row.get("event") == "range_plan_finished"
        }
        with TemporaryDirectory() as root:
            self.transfer(root, "overload.bin")
        transfer_id = self._wait_for_finished_transfer_id(prior_ids)
        events = [row for row in self._range_events() if row.get("transfer_id") == transfer_id]
        reasons = [row["details"]["reason"] for row in events
                   if row["event"] == "range_probe_decision"]
        self.assertIn("upshift_trial", reasons)
        self.assertIn("downshift_trial", reasons)
        self.assertIn("downshift_improved_goodput", reasons)
        self.assertEqual(self.server.peak, 4)

    @staticmethod
    def _range_events():
        return [json.loads(line) for line in session().stderr_tail().splitlines()
                if line.startswith('{"details":')]

    def _wait_for_finished_transfer_id(self, prior_ids, timeout=2.0):
        deadline = monotonic() + timeout
        while monotonic() < deadline:
            for row in reversed(self._range_events()):
                tid = row.get("transfer_id")
                if row.get("event") == "range_plan_finished" and tid and tid not in prior_ids:
                    return tid
            sleep(0.01)
        self.fail("range_plan_finished event did not arrive on transfer-core stderr")

    def test_two_files_share_the_same_origin_cap_and_both_complete(self):
        with TemporaryDirectory() as root, ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.transfer, root, "first.bin", "adaptive", 4, 2)
            second = pool.submit(self.transfer, root, "second.bin", "adaptive", 4, 2)
            # Only against a hang: a shared Mac runner needed more than 35 s for what takes 7 s on a PC.
            first.result(timeout=120)
            second.result(timeout=120)
        self.assertEqual(self.server.peak, 2)

    def test_explicit_single_connection_ceiling_is_respected(self):
        with TemporaryDirectory() as root:
            self.transfer(root, "single.bin", ceiling=1)
        self.assertEqual(self.server.requests, 1)

    def test_adaptive_pause_checkpoints_ranges_for_resume(self):
        name = "resume.bin"
        url = f"http://127.0.0.1:{self.server.server_port}/{name}"
        backend = RustTransferBackend(max_segments=4, min_segment_size=MIB, planner_mode="adaptive")
        item = ResolvedItem("generic", url, name, direct_url=url, size=len(PAYLOAD),
                            checksum=f"sha256:{DIGEST}")
        control = SimpleNamespace(pause=Event(), cancel=Event())

        def pause_after_payload(size):
            if size >= 2 * MIB:
                control.pause.set()

        with TemporaryDirectory() as root:
            with self.assertRaises(DownloadPaused):
                backend.download(item, root, progress=pause_after_payload, control=control)
            checkpoint = Path(root) / "resume.bin.part.ranges.json"
            self.assertTrue(json.loads(checkpoint.read_text())["ranges"])
            self.transfer(root, name)
            self.assertFalse(checkpoint.exists())

    def test_immediate_pause_releases_admission_for_the_next_transfer(self):
        core = session()
        url = f"http://127.0.0.1:{self.server.server_port}/paused.bin"
        with TemporaryDirectory() as root:
            transfer_id, inbox = core.start_download({
                "url": url, "root": root, "relative_path": "paused.bin",
                "planner_mode": "adaptive", "planner_origin_limit": 1,
            })
            try:
                response = wait_for_result(
                    inbox, progress=None, on_total=None,
                    should_pause=lambda: True, should_cancel=lambda: False,
                    request_stop=lambda cancel: core.stop(transfer_id, cancel=cancel),
                )
            finally:
                core.finish(transfer_id)
            self.assertEqual(response["error"]["code"], "PAUSED")
            self.transfer(root, "next.bin", origin_limit=1)

    def test_production_allocator_replays_a_snapshot_without_a_download(self):
        demand = {"remaining": 10 * MIB, "ceiling": 4, "flow_rate": MIB,
                  "shared_rate": None, "scope": 0, "priority": 0}
        snapshot = {"version": 1, "budget": 4, "scope_caps": [3],
                    "demands": [demand, {**demand, "remaining": 2 * MIB}]}
        result, _generation = session().request("range_plan_replay", snapshot, timeout=5)
        self.assertEqual(result["widths"], [2, 1])
        with self.assertRaisesRegex(RuntimeError, "unsupported planner snapshot"):
            session().request("range_plan_replay", {**snapshot, "version": 2}, timeout=5)

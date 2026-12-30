"""Small faults found by reading the logs of 2026-09 to 2026-12."""
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from engine.concurrency_auditor import classify_host_pressure
from engine.db import TaskStore
from engine.events import EventPublisher
from engine.favicons import FaviconCache
from engine.lifecycle import STAGE_TRANSITIONS as TRANSITIONS
from engine.service import EngineService
from engine.vpn_orchestrator import VpnRotationOrchestrator


class LogAuditTests(unittest.TestCase):
    def test_a_batch_of_events_is_acknowledged_together(self):
        with tempfile.TemporaryDirectory() as root:
            store = TaskStore(Path(root) / "t.sqlite3")
            try:
                events = EventPublisher(store)
                ids = [events.emit("Test", None, {"n": n}) for n in range(5)]
                events.acknowledge_many(ids[:4])
                self.assertEqual([e["id"] for e in events.pending()], [ids[4]])
            finally:
                store.close()

    def test_resume_does_not_pass_on_a_revision_it_already_checked(self):
        service = EngineService.__new__(EngineService)
        for name in ("store", "events", "_wake_pump", "_assert_task_can_activate"):
            setattr(service, name, MagicMock())
        service._controls, service._loop = {}, None
        service._check_task_revision = MagicMock(return_value=MagicMock(state="paused"))
        real, calls = service.dispatch, []
        service.dispatch = lambda method, params=None: calls.append((method, params))
        real("resume_task", {"id": "a", "expected_revision": 1})
        service._check_task_revision.assert_called_once_with("a", 1)
        self.assertEqual(calls, [("download_task", {"id": "a", "secrets": {}})])

    def test_dotted_text_and_addresses_have_no_icon_to_fetch(self):
        icons = FaviconCache.__new__(FaviconCache)
        icons._lock, icons._hints = MagicMock(), {}
        for host in ("127.0.0.1", "1.1m", "o.b..", "b.y.o.b."):
            self.assertEqual(icons._candidates(host), [], host)
        self.assertEqual(len(icons._candidates("cdn.example.com")), 2)

    def test_an_extraction_can_go_back_to_the_queue(self):
        self.assertIn("unraring_pending", TRANSITIONS["unraring_extracting"])

    def test_a_plain_403_is_not_a_throttle_because_of_our_own_label(self):
        plain = "THROTTLED:403:0.000"
        self.assertIsNone(classify_host_pressure(status_code=403, response_text=plain, error_text=plain))
        self.assertEqual(classify_host_pressure(status_code=403, response_text=plain + " Too many connections"),
                         "http_403_throttle")

    def rotate_together(self, first, second):
        rotation, moves, results = VpnRotationOrchestrator(), [], []

        def move(_service, current, **_options):
            moves.append(current)
            time.sleep(0.2)
            return {"route": {"id": f"exit-{len(moves)}"}, "ip_changed": True}

        rotation._rotate = move
        threads = [threading.Thread(target=lambda c=c: results.append(rotation.rotate(None, c)["route"]["id"]))
                   for c in (first, second)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        return rotation, moves, results

    def test_downloads_leaving_one_route_together_share_the_move(self):
        rotation, moves, results = self.rotate_together("usa", "usa")
        self.assertEqual((moves, results), (["usa"], ["exit-1", "exit-1"]))
        self.assertEqual(rotation.rotate(None, "usa")["route"]["id"], "exit-2", "a later request must move again")

    def test_downloads_on_different_routes_each_move(self):
        _, moves, _ = self.rotate_together("usa", "japan")
        self.assertEqual(sorted(moves), ["japan", "usa"])


if __name__ == "__main__":
    unittest.main()

"""A held-back queued task says why (engine paused, scheduled) instead of a bare "Starting"."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from engine.service import EngineService


def _wait_for(service: EngineService, task_id: str, code: str, timeout: float = 8.0) -> dict:
    deadline = time.monotonic() + timeout
    last: dict = {}
    while time.monotonic() < deadline:
        tasks = service.dispatch("ui_snapshot", {"sections": ["tasks"]}).get("tasks") or []
        last = next((t for t in tasks if t["id"] == task_id), {})
        if (last.get("queue_wait") or {}).get("code") == code:
            return last
        time.sleep(0.1)
    raise AssertionError(f"queue_wait {code!r} never appeared; last task payload: {last.get('queue_wait')}")


class QueueWaitReasonTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.service = EngineService(Path(self._tmp.name))

    def tearDown(self) -> None:
        self.service.close()
        self._tmp.cleanup()

    def test_paused_engine_is_named(self) -> None:
        self.service.dispatch("pause_engine", {})
        task = self.service.dispatch("add_task", {"url": "https://example.test/a.bin", "destination": self._tmp.name})
        payload = _wait_for(self.service, task["id"], "engine_paused")
        self.assertEqual(payload["queue_wait"]["label"], "All downloads paused")

    def test_scheduled_task_reports_when_it_starts(self) -> None:
        start_at = time.time() + 600
        task = self.service.dispatch("add_task", {
            "url": "https://example.test/b.bin", "destination": self._tmp.name, "scheduled_at": start_at,
        })
        payload = _wait_for(self.service, task["id"], "scheduled")
        self.assertAlmostEqual(payload["queue_wait"]["until"], start_at, delta=1.0)

    def test_reason_bumps_the_tasks_revision(self) -> None:
        before = self.service.dispatch("ui_snapshot", {"sections": ["tasks"]})["section_revisions"]["tasks"]
        self.service.dispatch("pause_engine", {})
        task = self.service.dispatch("add_task", {"url": "https://example.test/c.bin", "destination": self._tmp.name})
        _wait_for(self.service, task["id"], "engine_paused")
        after = self.service.dispatch("ui_snapshot", {"sections": ["tasks"]})["section_revisions"]["tasks"]
        self.assertNotEqual(before, after)


if __name__ == "__main__":
    unittest.main()

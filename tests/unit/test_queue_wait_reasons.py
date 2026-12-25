"""A held-back queued task says why (engine paused, scheduled) instead of a bare "Starting"."""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from engine.models import DownloadTask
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

    def test_a_free_limit_is_named_and_the_download_starts_when_it_ends(self) -> None:
        started = threading.Event()

        async def enqueue(*_args, **_kwargs):
            started.set()

        until = time.time() + 3
        with patch.object(self.service, "_enqueue_task", enqueue):
            task = DownloadTask("https://example.test/d.bin", self._tmp.name, scheduled_at=until,
                                user_challenge={"free_limit_until": until})
            self.service.store.save(task)
            self.service._wake_pump()
            _wait_for(self.service, task.id, "free_limit", timeout=2.5)
            self.assertFalse(started.is_set())
            self.assertTrue(started.wait(15), "the download never started after the limit ended")
        self.assertGreaterEqual(time.time(), until)

    def test_reason_bumps_the_tasks_revision(self) -> None:
        before = self.service.dispatch("ui_snapshot", {"sections": ["tasks"]})["section_revisions"]["tasks"]
        self.service.dispatch("pause_engine", {})
        task = self.service.dispatch("add_task", {"url": "https://example.test/c.bin", "destination": self._tmp.name})
        _wait_for(self.service, task["id"], "engine_paused")
        after = self.service.dispatch("ui_snapshot", {"sections": ["tasks"]})["section_revisions"]["tasks"]
        self.assertNotEqual(before, after)


if __name__ == "__main__":
    unittest.main()

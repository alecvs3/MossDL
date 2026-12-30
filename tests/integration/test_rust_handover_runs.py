"""What Rust hands over stays with this engine until it ends; the rest of the queue is Rust's."""
from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path

from engine import resolve_for_rust, rust_handover
from engine.db import TaskStore
from engine.models import DownloadTask, ResolvedItem
from engine.service import EngineService

URL = "https://locker.example/f/abc"


def _task(store, task_id: str, state: str = "paused", **fields) -> DownloadTask:
    task = DownloadTask(id=task_id, source_url=URL, destination=str(Path(tempfile.gettempdir()) / task_id),
                        display_name="f.bin", provider="demo_locker", backend="rust", state=state, **fields)
    store.save(task)
    return task


@contextmanager
def _engine(seed=None):
    names = {"MOSSDL_SCHEDULER_OWNER": "rust", "TRANSFER_MANAGED_BY_RUST_CONTROL_PLANE": "1"}
    before = {name: os.environ.get(name) for name in names}
    os.environ.update(names)
    with tempfile.TemporaryDirectory() as tmp:
        if seed:
            store = TaskStore(Path(tmp) / "downloads.sqlite3")
            seed(store)
            store.close()
        svc = EngineService(tmp)
        try:
            svc.store.set_setting("ui_settings", {"general": {"orchestratorMode": "rust_authoritative"}})
            yield svc
        finally:
            svc.close()
            for name, value in before.items():
                os.environ.pop(name, None) if value is None else os.environ.__setitem__(name, value)


class HandedOverDownloadTests(unittest.TestCase):
    def _run_counter(self, svc, end_state: str = "queued"):
        runs: list[str] = []
        ran = threading.Semaphore(0)

        async def fake_run(task_id, *_args):
            runs.append(task_id)
            task = svc.store.get(task_id)
            task.state = end_state
            svc.store.save(task)
            svc._wake_pump()  # As `_transition` does; a queue that was empty is looked at every 15 s only.
            ran.release()

        svc._run_task_async = fake_run
        return runs, ran

    def _hand_over(self, svc, task_id: str):
        return svc.dispatch("download_task", {"id": task_id, "_rust_handed_off": True, "route_profile_id": "direct"})

    def test_a_download_left_queued_is_started_again(self) -> None:
        with _engine() as svc:
            _task(svc.store, "h1")
            _task(svc.store, "rusts", "queued")
            runs, ran = self._run_counter(svc)
            self._hand_over(svc, "h1")
            for _ in range(2):
                self.assertTrue(ran.acquire(timeout=10), "the queued download was never started again")
            self.assertEqual(set(runs), {"h1"}, "a download of Rust's queue was started")

    def test_it_waits_for_the_time_the_site_gave(self) -> None:
        with _engine() as svc:
            _task(svc.store, "h2")
            _runs, ran = self._run_counter(svc)
            svc.dispatch("pause_engine", {})
            self._hand_over(svc, "h2")
            self.assertTrue(ran.acquire(timeout=10), "Rust had admitted it; a stale pause here must not hold it")
            self.assertFalse(ran.acquire(timeout=1.5), "all downloads are paused")
            task = svc.store.get("h2")
            task.scheduled_at = time.time() + 3600
            svc.store.save(task)
            svc.store.set_setting("engine_paused", False)  # As Rust writes it.
            self.assertFalse(ran.acquire(timeout=1.5), "started before the free limit ended")
            task.scheduled_at = None
            svc.store.save(task)
            self.assertTrue(ran.acquire(timeout=10), "Resume all in Rust did not reach this engine")

    def test_a_stopped_download_is_rusts_again(self) -> None:
        for method, state in (("pause_task", "paused"), ("cancel_task", "canceled")):
            with self.subTest(method), _engine() as svc:
                task = _task(svc.store, "h3")
                release = threading.Event()

                async def busy(*_args):
                    import asyncio
                    while not release.is_set():
                        await asyncio.sleep(0.02)

                svc._run_task_async = busy
                self._hand_over(svc, task.id)
                self.assertTrue(rust_handover.runs_here(svc, task.id))
                control = svc._controls[task.id]
                svc.dispatch(method, {"id": task.id})
                self.assertTrue((control.pause if state == "paused" else control.cancel).is_set())
                self.assertEqual(svc.store.get(task.id).state, state)
                self.assertFalse(rust_handover.runs_here(svc, task.id))
                release.set()

    def test_waking_this_engine_leaves_rusts_queue_alone(self) -> None:
        def seed(store) -> None:
            _task(store, "waits", "queued")
            _task(store, "orphan", "downloading")

        with _engine(seed) as svc:
            self.assertEqual(svc.store.get("waits").state, "queued")
            self.assertEqual(svc.store.get("orphan").state, "paused")

    def test_a_lookup_without_an_address_does_not_answer_with_the_page(self) -> None:
        item = ResolvedItem(provider="demo_locker", source_url=URL, display_name="f.html", relative_path="f.html")
        self.assertEqual(resolve_for_rust._serialize_ephemeral_item(item)["direct_url"], "")


if __name__ == "__main__":
    unittest.main()

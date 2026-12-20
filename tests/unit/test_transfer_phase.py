import asyncio
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from engine.models import DownloadTask, ResolvedItem
from engine.service import EngineService, _TaskControl
from engine.transfer_phase import ItemProgress, TransferPhases


class TransferPhaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_active_item_wins_over_sibling_waits_and_retries(self):
        publish = Mock()
        phases = TransferPhases(publish)
        start = Mock()
        active = ItemProgress(phases, 0, Mock(), start)
        sibling = ItemProgress(phases, 1, Mock(), Mock())
        active.waiting("storage")
        await asyncio.sleep(0)
        publish.assert_called_with("waiting_slot", "storage", False)
        active.admit()
        active(0)
        publish.assert_called_with("connecting", None, True)
        active(20)
        sibling.waiting("rate")
        await asyncio.sleep(0)
        publish.assert_called_with("transferring", None, False)
        phases.set(0, "done")
        publish.assert_called_with("waiting_slot", "rate", False)
        sibling.admit()
        publish.assert_called_with("connecting", None, False)
        sibling(5)
        publish.assert_called_with("transferring", None, False)
        start.assert_called_once()

    async def test_permit_wait_has_no_start_clock_or_false_eta(self):
        with TemporaryDirectory() as temp:
            service = EngineService(Path(temp))
            url = "https://fixture.example/demo.bin"
            item = ResolvedItem("generic", url, "demo.bin", direct_url=url, size=1024)
            task = DownloadTask(url, temp, display_name=item.display_name, state="queued", resolved=[item])
            service.store.save(task)
            seen = []

            @asynccontextmanager
            async def hold_slot(_resources, _item):
                await asyncio.sleep(0)
                seen.append(service.store.get(task.id))
                service._stall_watchdog_state[task.id] = ("downloading", 1.0, 0.0)
                yield

            def download(item, destination, progress, control, **kwargs):
                seen.append(service.store.get(task.id))
                progress(512)
                seen.append(service.store.get(task.id))
                path = Path(temp) / item.display_name
                path.write_bytes(b"x" * item.size)
                progress(item.size)
                return path

            try:
                with patch.object(service.resolution_broker, "resolve", return_value=[item]), \
                        patch.object(service.rust_backend, "available", return_value=True), \
                        patch.object(service.rust_backend, "download", side_effect=download), \
                        patch.object(type(service.resources), "item_slot", hold_slot), \
                        patch.object(service, "_on_download_completed", return_value=None):
                    await service._run_task_async(task.id, {}, _TaskControl(), "rust")
                final = service.store.get(task.id)
                self.assertEqual(final.state, "completed", final.error)
                waiting, connecting, moving = seen
                self.assertEqual(waiting.stage_detail["wait_reason"], "provider")
                self.assertEqual(waiting.stage_detail["transfer_phase"], "waiting_slot")
                self.assertIsNone(waiting.started_at)
                self.assertIsNone(waiting.eta_seconds)
                self.assertIsNotNone(connecting.started_at)
                self.assertEqual(connecting.stage_detail["transfer_phase"], "connecting")
                self.assertEqual(moving.stage_detail["transfer_phase"], "transferring")
                self.assertNotIn(task.id, service._stall_watchdog_state)
                events = [e["event_type"] for e in service.store.events_since() if e["task_id"] == task.id]
                self.assertEqual(events.count("TaskStarted"), 1)
                self.assertEqual(events.count("TaskAdmitted"), 1)
            finally:
                service.close()

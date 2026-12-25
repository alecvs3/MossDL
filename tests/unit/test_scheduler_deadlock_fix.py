from __future__ import annotations
import asyncio
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from engine.service import EngineService, _TaskControl
from engine.models import DownloadTask, ResolvedItem
from engine.errors import NeedsCaptcha
from engine.captcha import CaptchaType


class SchedulerDeadlockFixTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = TemporaryDirectory()
        self.service = EngineService(Path(self.temp_dir.name))

    def tearDown(self) -> None:
        self.service.close()
        self.temp_dir.cleanup()

    def test_challenge_yields_scheduler_slot_immediately(self) -> None:
        task = DownloadTask(
            id='task-test-challenge',
            source_url='https://datanodes.to/download/test',
            destination=str(Path(self.temp_dir.name) / 'file.bin'),
            state='downloading',
            resolved=[
                ResolvedItem(
                    'datanodes',
                    'https://datanodes.to/download/test',
                    'file.bin',
                    direct_url='https://datanodes.to/cdn/file.bin',
                )
            ],
        )
        self.service.store.save(task)

        mock_challenge = {'page_url': 'https://datanodes.to/download/test', 'site_key': '0x4ABC'}

        async def _run_and_assert() -> None:
            gate = asyncio.Event()

            async def _pending_solve(*_args, **_kwargs):
                await gate.wait()
                return {'turnstile_token': 'dummy_token', 'cf_clearance': 'dummy_clearance'}

            with patch.object(self.service.captcha, 'request_solution', new_callable=AsyncMock) as mock_solve:
                mock_solve.side_effect = _pending_solve
                control = self.service._controls.get(task.id) or _TaskControl()
                with patch.object(self.service.plugins, 'resolve_chain', return_value=task.resolved), \
                     patch.object(self.service, '_download_item_with_refresh', side_effect=NeedsCaptcha('Check needed', CaptchaType.TURNSTILE, mock_challenge)):
                    # _run_task_async must return immediately (yielding the scheduler slot)
                    # even while captcha.request_solution is still pending.
                    await asyncio.wait_for(
                        self.service._run_task_async(task.id, {}, control, None),
                        timeout=5.0,
                    )

                updated = self.service.store.get(task.id)
                self.assertEqual(updated.state, 'needs_user')
                for pending in list(asyncio.all_tasks()):
                    if pending is not asyncio.current_task():
                        pending.cancel()

        asyncio.run(_run_and_assert())


if __name__ == '__main__':
    unittest.main()

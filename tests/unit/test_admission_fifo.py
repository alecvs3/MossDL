"""Admission order must survive immediate retries, resizing and cancellation."""

import asyncio
import unittest

from engine.limits import AdaptiveHostWindow
from engine.storage_concurrency import ResizableSemaphore


async def release(gate):
    if isinstance(gate, AdaptiveHostWindow):
        await gate.release(None)
    else:
        await gate.release()


class AdmissionFifoTests(unittest.IsolatedAsyncioTestCase):
    async def test_reacquisition_cannot_pass_queued_siblings(self):
        for gate in (AdaptiveHostWindow(1), ResizableSemaphore(1)):
            with self.subTest(gate=type(gate).__name__):
                admitted = []

                async def run(index):
                    await gate.acquire()
                    admitted.append(index)
                    await release(gate)

                async def scenario():
                    await gate.acquire()
                    waiting = [asyncio.create_task(run(i)) for i in range(8)]
                    await asyncio.sleep(0)  # Enqueue all siblings before the release.
                    await release(gate)
                    await run(8)  # No yield between release and reacquiring.
                    await asyncio.gather(*waiting)

                await asyncio.wait_for(scenario(), 2)
                self.assertEqual(admitted, list(range(9)))

    async def test_cancel_middle_then_cancel_woken_head(self):
        for gate in (AdaptiveHostWindow(1), ResizableSemaphore(1)):
            with self.subTest(gate=type(gate).__name__):
                await gate.acquire()
                head, middle, tail = [asyncio.create_task(gate.acquire()) for _ in range(3)]
                await asyncio.sleep(0)
                middle.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await middle
                await release(gate)
                head.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await head
                await asyncio.wait_for(tail, 2)
                await release(gate)
                if isinstance(gate, ResizableSemaphore):
                    self.assertEqual((gate.waiters, gate.in_use), (0, 0))
                else:
                    self.assertEqual(gate.in_flight, 0)

    async def test_storage_rechecks_shrink_and_fills_multiple_slots_on_thread_resize(self):
        gate = ResizableSemaphore(2)
        await gate.acquire()
        await gate.acquire()
        first, second, last = [asyncio.create_task(gate.acquire()) for _ in range(3)]
        await asyncio.sleep(0)
        await gate.release()
        gate.resize(1)
        await asyncio.sleep(0)
        self.assertEqual((gate.in_use, gate.waiters), (1, 3))
        await asyncio.to_thread(gate.resize, 3)
        await asyncio.wait_for(asyncio.gather(first, second), 2)
        self.assertFalse(last.done())
        self.assertEqual((gate.in_use, gate.waiters), (3, 1))
        await gate.release()
        await asyncio.wait_for(last, 2)
        for _ in range(3):
            await gate.release()
        self.assertEqual((gate.in_use, gate.waiters), (0, 0))

    async def test_breaker_can_close_after_wake_then_warm_start_fills_slots(self):
        class Auditor:
            limit = None

            def breaker_admission_limit(self, host):
                return self.limit

        auditor = Auditor()
        gate = AdaptiveHostWindow(3, initial_window=2, host="example.test", auditor=auditor)
        await gate.acquire()
        await gate.acquire()
        first, second = [asyncio.create_task(gate.acquire()) for _ in range(2)]
        await asyncio.sleep(0)
        await gate.release(None)
        auditor.limit = 1
        await asyncio.sleep(0)
        self.assertEqual(gate.in_flight, 1)
        self.assertFalse(first.done())
        auditor.limit = None
        await gate.warm_start(3)
        await asyncio.wait_for(asyncio.gather(first, second), 2)
        self.assertEqual(gate.in_flight, 3)
        for _ in range(3):
            await gate.release(None)

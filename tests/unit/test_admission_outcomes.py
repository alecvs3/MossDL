"""Admission scores the host only for what the host did, and never leaks a slot."""
from __future__ import annotations

import asyncio
import errno
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from engine import limits
from engine.errors import DownloadCanceled, DownloadPaused, NeedsUser
from engine.limits import AdaptiveHostWindow, AdaptiveTransferController, ResourceManager, SchedulerPolicy, is_local_outcome
from engine.models import ResolvedItem
from engine.rust_session import CoreUnavailable

KEY = "generic:-:files.example"


def _item() -> ResolvedItem:
    url = "https://files.example/a.bin"
    return ResolvedItem("generic", url, "a.bin", direct_url=url)


def _row(resources: ResourceManager) -> dict:
    return next(row for row in resources.adaptive.snapshot() if row["key"] == KEY)


class LocalOutcomeTests(unittest.TestCase):
    def test_only_the_hosts_own_failures_count_against_it(self):
        for error in (asyncio.CancelledError(), DownloadPaused("p"), DownloadCanceled("c"),
                      NeedsUser("n"), CoreUnavailable("gone"), OSError(errno.ENOSPC, "full")):
            self.assertTrue(is_local_outcome(error), repr(error))
        for error in (RuntimeError("HTTP 500"), OSError(errno.ECONNRESET, "reset"), TimeoutError()):
            self.assertFalse(is_local_outcome(error), repr(error))

    def test_a_pause_keeps_the_width_and_a_host_failure_halves_it(self):
        async def leave_with(error):
            resources = ResourceManager(SchedulerPolicy(per_provider_transfers=4))
            with self.assertRaises(type(error)):
                async with resources.item_slot(_item()):
                    raise error
            return _row(resources)

        paused = asyncio.run(leave_with(DownloadPaused("paused")))
        self.assertEqual((paused["concurrency"], paused["in_flight"]), (4, 0))
        self.assertEqual(paused["cooldown_remaining"], 0.0)
        failed = asyncio.run(leave_with(RuntimeError("HTTP 503")))
        self.assertEqual((failed["concurrency"], failed["in_flight"]), (2, 0))
        self.assertGreater(failed["cooldown_remaining"], 0.0)

    def test_a_neutral_release_leaves_the_host_window_alone(self):
        async def exercise():
            window = AdaptiveHostWindow(8, initial_window=4)
            await window.acquire()
            await window.release(None)
            self.assertEqual((window.window, window.in_flight), (4, 0))
            await window.acquire()
            await window.release(False)
            self.assertEqual(window.window, 2)

        asyncio.run(exercise())


class CancelledAdmissionTests(unittest.TestCase):
    def test_cancelling_a_queued_item_does_not_strand_its_slot(self):
        async def exercise():
            resources = ResourceManager(SchedulerPolicy(per_provider_transfers=1))
            async with resources.item_slot(_item()):
                queued = asyncio.create_task(self._hold(resources))
                await asyncio.sleep(0.2)
                queued.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await queued
            # Were the abandoned waiter to take the freed slot, this would hang.
            async with asyncio.timeout(3):
                async with resources.item_slot(_item()):
                    self.assertEqual(_row(resources)["in_flight"], 1)
            row = _row(resources)
            self.assertEqual((row["in_flight"], row["concurrency"]), (0, 1))

        asyncio.run(exercise())

    def test_a_permit_granted_after_the_cancel_is_handed_back(self):
        async def exercise():
            resources = ResourceManager(SchedulerPolicy(per_provider_transfers=2))
            granted, real = threading.Event(), resources.adaptive.acquire

            def slow_acquire(key, **options):
                granted.wait(5)
                return real(key, **{**options, "abort": None})

            with mock.patch.object(resources.adaptive, "acquire", slow_acquire):
                waiting = asyncio.create_task(self._hold(resources))
                await asyncio.sleep(0.1)
                waiting.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await waiting
                granted.set()
                await asyncio.sleep(0.3)
            self.assertEqual(_row(resources)["in_flight"], 0)

        asyncio.run(exercise())

    @staticmethod
    async def _hold(resources: ResourceManager) -> None:
        async with resources.item_slot(_item()):
            await asyncio.sleep(60)


class RecoveryTests(unittest.TestCase):
    def test_width_returns_while_work_waits_without_any_completion(self):
        with mock.patch.object(limits, "RECOVERY_SECONDS", 0.2):
            controller = AdaptiveTransferController(global_concurrency=8)
            first = controller.acquire("host", ceiling=2, initial_concurrency=2)
            controller.acquire("host").finish(False, retry_after=0.05)
            self.assertEqual(controller.snapshot()[0]["concurrency"], 1)
            started = time.monotonic()
            second = controller.acquire("host")  # `first` is still running
            self.assertGreaterEqual(time.monotonic() - started, 0.15)
            self.assertEqual(controller.snapshot()[0]["concurrency"], 2)
            first.finish()
            second.finish()

    def test_an_idle_host_does_not_regain_width_it_is_not_using(self):
        with mock.patch.object(limits, "RECOVERY_SECONDS", 0.0):
            controller = AdaptiveTransferController(global_concurrency=8)
            controller.acquire("host", ceiling=4, initial_concurrency=4).finish(False, retry_after=0.01)
            time.sleep(0.4)
            controller.acquire("host").finish()
            self.assertEqual(controller.snapshot()[0]["concurrency"], 2)


if __name__ == "__main__":
    unittest.main()

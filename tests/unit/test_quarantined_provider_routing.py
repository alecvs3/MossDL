"""A quarantined dedicated host must not fall through to the generic provider.

Observed in v0.2.1: three plugin faults quarantined MEGA, and every mega.nz
link was then resolved as a generic download of the site's HTML page.
"""

from __future__ import annotations

import asyncio
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

from engine.errors import EngineError, ProviderQuarantined
from engine.models import DownloadTask, ResolvedItem
from engine.plugins import QUARANTINE_PROBATION_SECONDS, PluginRegistry
from engine.reliability import FailureClass, classify_failure, decide_retry
from engine.service import EngineService, _TaskControl
from engine.telemetry import telemetry_bus

MEGA = "https://mega.nz/file/AbCdEfGh#secretkeysecretkeysecretkeysecretkeysecretk"


class QuarantinedProviderRoutingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.registry = PluginRegistry()
        self.addCleanup(self.registry.close)

    def _quarantine_by_faults(self, provider_id: str) -> None:
        class FaultyWorker:
            def call(self, *_args, **_kwargs):
                raise EngineError("'h'")

        class FaultyPool:
            def acquire(self, timeout=None):
                return FaultyWorker()

            def release(self, _proc):
                return None

        with patch.object(self.registry, "_pool", return_value=FaultyPool()):
            for _ in range(3):
                with self.assertRaises(EngineError):
                    self.registry._call(provider_id, "resolve", {"url": MEGA})
        self.assertTrue(self.registry.is_quarantined(provider_id))

    def test_quarantined_host_raises_a_temporary_error_on_every_entry_point(self) -> None:
        self.assertEqual(self.registry.provider_for(MEGA), "mega")
        self._quarantine_by_faults("mega")
        for entry in (self.registry.provider_for, self.registry.inspect_url, self.registry.resolve,
                      self.registry.enumerate, self.registry.resolve_chain):
            with self.subTest(entry=entry.__name__), \
                    patch("engine.providers.generic.GenericProvider.resolve") as generic:
                with self.assertRaises(ProviderQuarantined) as raised:
                    entry(MEGA)
                generic.assert_not_called()
                self.assertIn("temporarily paused", str(raised.exception))
                self.assertEqual(raised.exception.provider_id, "mega")
        self.assertEqual(self.registry.detect_provider(MEGA), "mega")
        self.assertEqual(self.registry.provider_for("https://example.test/file.zip"), "generic")

    def test_redirect_into_a_quarantined_host_is_not_downloaded_as_a_page(self) -> None:
        self.registry.set_state("mega", quarantined=True)
        landed = ResolvedItem("generic", "https://example.test/go", "AbCdEfGh", direct_url=MEGA,
                              metadata={"content_type": "text/html", "final_url": MEGA, "redirected": True})
        with patch.object(self.registry, "resolve", return_value=[landed]):
            with self.assertRaises(ProviderQuarantined):
                self.registry.resolve_chain("https://example.test/go")

    def test_probation_lifts_the_quarantine(self) -> None:
        # A row persisted long before this fault must not lift it immediately.
        self.registry.health["mega"]["updated_at"] = time.time() - 10_000
        self._quarantine_by_faults("mega")
        with self.assertRaises(ProviderQuarantined) as raised:
            self.registry.provider_for(MEGA)
        self.assertLessEqual(raised.exception.retry_in, QUARANTINE_PROBATION_SECONDS)
        later = time.time() + raised.exception.retry_in + 1.0
        with patch("engine.plugins.time.time", return_value=later):
            self.assertEqual(self.registry.provider_for(MEGA), "mega")

    def test_user_disabled_provider_keeps_the_generic_fallback(self) -> None:
        self.registry.set_state("mega", enabled=False, quarantined=True)
        self.assertEqual(self.registry.provider_for(MEGA), "generic")

    def test_disqualifying_condition_is_logged_without_the_link_secret(self) -> None:
        for state, reason in (({"quarantined": True}, "quarantined"),
                              ({"quarantined": False, "enabled": False}, "disabled")):
            self.registry.set_state("mega", **state)
            with patch.object(telemetry_bus, "record") as record:
                self.registry.detect_provider(MEGA)
            contexts = [call.kwargs["context"] for call in record.call_args_list
                        if "[PROVIDER_SKIPPED]" in call.kwargs["message"]]
            self.assertEqual([(c["provider_id"], c["reason"]) for c in contexts], [("mega", reason)])
            self.assertNotIn("secretkey", str(contexts))

    def test_error_is_retryable_and_never_counts_as_host_pressure(self) -> None:
        error = ProviderQuarantined("mega", "MEGA", 240.0)
        self.assertEqual(classify_failure(error), FailureClass.TRANSIENT_NETWORK)
        self.assertTrue(decide_retry(error, 0).retry)
        self.assertFalse(hasattr(error, "retry_after"))


class QuarantinedTaskTests(unittest.TestCase):
    def test_task_waits_out_the_probation_then_fails_with_the_clear_error(self) -> None:
        with TemporaryDirectory() as folder:
            service = EngineService(Path(folder))
            try:
                service.plugins.set_state("mega", quarantined=True)
                task = DownloadTask(id="task-quarantined", source_url=MEGA, destination=folder, state="queued")
                service.store.save(task)
                with patch.object(service.shortlink_resolver, "resolve_chain", new=AsyncMock(return_value=(MEGA, []))),                         patch.object(service, "_requeue_task_later") as requeue,                         patch("engine.service.host_control.record_stream_denied") as denied:
                    asyncio.run(service._run_task_async(task.id, {}, _TaskControl(), None))
                    queued = service.store.get(task.id)
                    self.assertEqual(queued.state, "queued")
                    self.assertEqual(queued.resolved, [])
                    self.assertGreater(requeue.call_args.kwargs["delay"], QUARANTINE_PROBATION_SECONDS - 60)
                    denied.assert_not_called()

                    queued.retry_count = service.resources.policy.max_retries
                    service.store.save(queued)
                    requeue.reset_mock()
                    asyncio.run(service._run_task_async(task.id, {}, _TaskControl(), None))
                    requeue.assert_not_called()
                failed = service.store.get(task.id)
                self.assertEqual(failed.state, "failed")
                self.assertIn("temporarily paused", failed.error or "")
            finally:
                service.close()


if __name__ == "__main__":
    unittest.main()

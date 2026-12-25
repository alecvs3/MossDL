import asyncio
import tempfile
import time
import unittest
from unittest.mock import patch

from engine.errors import ProviderMappedError, QuotaExceeded
from engine.models import DownloadTask, ResolvedItem
from engine.service import EngineService, _TaskControl


class QuotaSignals(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.service = EngineService(temp.name)
        self.addCleanup(self.service.close)
        # These tests invoke _run_task_async directly; pause the background pump
        # so it cannot race on queued tasks and record a second route attempt.
        self.service._engine_paused = True
        self.task = DownloadTask("https://storage.test/file.zip", temp.name, size=100)
        self.service.store.save(self.task)

    def run_worker(self, error):
        service = self.service
        with patch.object(service.resolution_broker, "resolve", side_effect=error), \
             patch.object(service, "_requeue_task_later"), \
             patch("engine.service.host_control.pressure_failure", return_value=None) as pressure:
            asyncio.run(service._run_task_async(self.task.id, {}, _TaskControl(), None))
        return pressure

    def test_mapped_quota_signals_route_and_provider(self):
        pressure = self.run_worker(ProviderMappedError("limit reached", "quota_exceeded", 429, 60))
        store = self.service.store
        self.assertEqual(store.list_route_attempts(self.task.id)[-1]["outcome"], "quota_exceeded")
        self.assertEqual(store.list_provider_attempts(self.task.id)[-1]["retry_after"], 60)
        pressure.assert_not_called()

    def test_a_limit_with_an_end_is_waited_for_and_retry_skips_the_wait(self):
        self.run_worker(ProviderMappedError("one file every 120 minutes", "quota", retry_after=7200))
        waiting = self.service.store.get(self.task.id)
        self.assertEqual((waiting.state, waiting.user_action), ("queued", None))
        self.assertAlmostEqual(waiting.scheduled_at, time.time() + 7200, delta=10)
        self.service.dispatch("pause_task", {"id": self.task.id})
        self.service._engine_paused = False
        resumed = self.service.dispatch("resume_task", {"id": self.task.id})
        self.assertEqual((resumed["state"], resumed["scheduled_at"]), ("queued", waiting.scheduled_at))
        self.service._engine_paused = True
        self.service.dispatch("retry_task", {"id": self.task.id})
        self.assertIsNone(self.service.store.get(self.task.id).scheduled_at)

    def test_retry_keeps_a_start_time_the_user_chose(self):
        self.task.scheduled_at = time.time() + 7200
        self.service.store.save(self.task)
        self.service.dispatch("retry_task", {"id": self.task.id})
        self.assertEqual(self.service.store.get(self.task.id).scheduled_at, self.task.scheduled_at)

    def test_a_limit_without_an_end_or_that_never_ends_asks_the_user(self):
        self.run_worker(ProviderMappedError("limit reached", "quota"))
        self.assertEqual(self.service.store.get(self.task.id).state, "needs_user")
        with patch("engine.service._MOST_QUOTA_WAITS", 1):
            self.run_worker(ProviderMappedError("limit reached", "quota", retry_after=60))
        self.assertEqual(self.service.store.get(self.task.id).state, "needs_user")

    def test_exhausted_routes_do_not_cycle(self):
        routes = self.service.routes
        routes.save({"id": "proxy", "kind": "socks5", "endpoint": "socks5://198.51.100.9:1080"})
        def _fake_health(profile_id, *_a, **_kw):
            pid = profile_id["id"] if isinstance(profile_id, dict) else str(profile_id)
            return {"healthy": True, "public_ip": "198.51.100.9" if pid == "proxy" else "203.0.113.1"}
        with patch.object(routes, "health", side_effect=_fake_health):
            self.run_worker(QuotaExceeded("limit reached", provider_id="fixture"))
            self.assertEqual(self.service.store.get(self.task.id).route_profile_id, "proxy")
            self.run_worker(RuntimeError("HTTP 509"))
            self.assertEqual(self.service.store.get(self.task.id).state, "needs_user")
            attempts = self.service.store.list_provider_attempts(self.task.id)
            self.assertEqual({row["status_code"] for row in attempts}, {429, 509})
            self.assertIn("fixture", {row["provider_id"] for row in attempts})

    def test_throttle_only_signals_host_pressure(self):
        self.run_worker(RuntimeError("HTTP 429 Too Many Requests")).assert_called_once()
        self.assertFalse(self.service.dispatch("provider_list_quota_locks", {"task_id": self.task.id}))
        self.assertEqual(len(self.service.store.list_route_attempts(self.task.id)), 1)

    def test_account_quota_does_not_rotate(self):
        with patch.object(self.service.routes, "next_healthy_route") as rotate:
            self.run_worker(QuotaExceeded("Account quota reached"))
        rotate.assert_not_called()
        self.assertEqual(len(self.service.store.list_route_attempts(self.task.id)), 1)
        self.assertIn("Change accounts", self.service.store.get(self.task.id).error)

    def test_local_budget_is_not_a_route_or_provider_failure(self):
        item = ResolvedItem("generic", self.task.source_url, "file.zip", size=100, direct_url=self.task.source_url)
        with patch.object(self.service.store, "reserve_daily_quota", return_value=False) as reserve:
            self.run_worker([[item]])
        reserve.assert_called_once()
        self.assertEqual(self.service.store.get(self.task.id).state, "needs_user")
        self.assertFalse(self.service.dispatch("provider_list_quota_locks", {"task_id": self.task.id}))
        self.assertEqual(len(self.service.store.list_route_attempts(self.task.id)), 1)

    def test_plugin_worker_preserves_quota_details(self):
        from pathlib import Path
        from shutil import copyfile
        from engine.plugins import PluginProcess
        from engine.transport_fallback import classify_failure

        folder = Path(self.task.destination) / "huggingface"
        folder.mkdir()
        manifest = Path(__file__).resolve().parents[2] / "plugins/huggingface/manifest.jsonc"
        copyfile(manifest, folder / manifest.name)
        (folder / "hooks.py").write_text(
            "from engine.errors import QuotaExceeded\n"
            "def resolve(params):\n"
            "    raise QuotaExceeded('limit reached', retry_after=90, status_code=403)\n",
            encoding="utf8",
        )
        worker = PluginProcess(folder)
        self.addCleanup(worker.close)
        with self.assertRaises(QuotaExceeded) as raised:
            worker.call("resolve", {"url": self.task.source_url})
        error = raised.exception
        self.assertEqual((error.provider_id, error.retry_after, error.status_code), ("huggingface", 90, 403))
        self.assertFalse(classify_failure(error).should_fallback)

    def test_transport_quota_preserves_scope_and_releases_permit(self):
        from engine.limits import AdaptiveTransferController
        from engine.reliability import TransportSignalError, classify_transport_signal

        signal = classify_transport_signal(403, "Account quota exceeded", {"Retry-After": "60"})
        self.assertEqual(signal.category, "quota")
        error = TransportSignalError(signal, "server refused")
        controller = AdaptiveTransferController(default_concurrency=4)
        permit = controller.acquire("fixture", ceiling=4)
        permit.settle(error)
        row = controller.snapshot()[0]
        self.assertEqual((row["in_flight"], row["concurrency"], row["cooldown_remaining"]), (0, 4, 0))
        self.run_worker(error)
        self.assertIn("Change accounts", self.service.store.get(self.task.id).error)

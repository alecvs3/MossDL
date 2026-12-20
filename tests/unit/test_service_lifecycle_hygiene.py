"""Focused unit tests for EngineService lifecycle hygiene and HTML preflight rejection."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from engine.models import DownloadTask, ResolvedItem  # noqa: E402
from engine.service import EngineService, _direct_html_rejection  # noqa: E402


def _make_stub_service() -> EngineService:
    svc = EngineService.__new__(EngineService)
    svc.store = MagicMock()
    svc.events = MagicMock()
    svc._log_task = MagicMock()
    svc._deleted_task_ids = set()
    svc._controls = {}
    svc._live_progress = {}
    svc._live_progress_rev = 0
    svc._telemetry_samples = {}
    svc._telemetry_session = {}
    svc._terminal_listeners = []
    svc._signal_multipart_transfer_events = MagicMock()
    svc._task_multipart_info = MagicMock(return_value=(False, None, None))
    svc._wake_pump = MagicMock()
    return svc


class ServiceLifecycleHygieneTests(unittest.TestCase):
    def test_inactive_transitions_zero_speed_eta_and_clear_needs_user_live_state(self) -> None:
        for target_state in ("paused", "failed", "canceled", "needs_user", "queued"):
            with self.subTest(target_state=target_state):
                svc = _make_stub_service()
                task = DownloadTask(
                    source_url="https://example.test/file.bin",
                    destination="N:\\dl",
                    id="t1",
                    state="downloading",
                    stage="downloading",
                    lease_id="lease-1",
                    heartbeat_at=123.0,
                    speed_bytes_per_second=8_347_699.74,
                    average_speed_bytes_per_second=6_000_000.0,
                    eta_seconds=593.9,
                )
                svc._live_progress["t1"] = {"completed_bytes": 100}
                svc._telemetry_samples["t1"] = [1]
                svc._telemetry_session["t1"] = {"x": 1}

                svc._transition(task, target_state, f"Task{target_state.title()}")

                self.assertEqual(task.speed_bytes_per_second, 0.0)
                self.assertEqual(task.average_speed_bytes_per_second, 0.0)
                self.assertIsNone(task.eta_seconds)
                self.assertNotIn("t1", svc._live_progress)
                self.assertNotIn("t1", svc._telemetry_samples)
                self.assertNotIn("t1", svc._telemetry_session)
                if target_state != "queued":
                    self.assertIsNone(task.lease_id)
                    self.assertIsNone(task.heartbeat_at)
                if target_state == "needs_user":
                    self.assertEqual(svc._live_progress_rev, 1)

    def test_paused_reason_clears_when_resuming_active_state(self) -> None:
        svc = _make_stub_service()
        task = DownloadTask(
            source_url="https://example.test/file.bin",
            destination="N:\\dl",
            id="t2",
            state="paused",
            paused_reason="Paused by user",
        )
        svc._transition(task, "downloading", "TaskDownloading")
        self.assertIsNone(task.paused_reason)

    def test_direct_html_rejection_only_blocks_non_provider_non_html_downloads(self) -> None:
        html_direct = ResolvedItem(
            provider="direct",
            source_url="https://example.test/file.zip",
            display_name="file.zip",
            direct_url="https://example.test/file.zip",
            metadata={"content_type": "text/html; charset=UTF-8"},
        )
        self.assertIn("HTML error page", _direct_html_rejection(html_direct) or "")

        real_html = ResolvedItem(
            provider="direct",
            source_url="https://example.test/index.html",
            display_name="index.html",
            direct_url="https://example.test/index.html",
            metadata={"content_type": "text/html; charset=UTF-8"},
        )
        self.assertIsNone(_direct_html_rejection(real_html))

        provider_item = ResolvedItem(
            provider="media",
            source_url="https://example.test/video",
            display_name="video.mp4",
            direct_url="https://example.test/video",
            metadata={"content_type": "text/html"},
        )
        self.assertIsNone(_direct_html_rejection(provider_item))

        binary_direct = ResolvedItem(
            provider="direct",
            source_url="https://example.test/file.zip",
            display_name="file.zip",
            direct_url="https://example.test/file.zip",
            metadata={"content_type": "application/zip"},
        )
        self.assertIsNone(_direct_html_rejection(binary_direct))


if __name__ == "__main__":
    unittest.main()

"""What survives a relaunch: downloads pause with their progress, History stays,
and Explore starts empty."""
from __future__ import annotations

import io
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from engine.db import TaskStore  # noqa: E402
from engine.models import DownloadTask  # noqa: E402
from engine.media_components import MediaComponents  # noqa: E402
from engine.service import EngineService, serve, telemetry_bus  # noqa: E402


class RelaunchTests(unittest.TestCase):
    def setUp(self):
        self._dir = TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.data = Path(self._dir.name)

    def test_unfinished_downloads_come_back_paused_with_their_progress(self):
        # The database as a closed app left it: no engine running while it is written.
        store = TaskStore(self.data / "downloads.sqlite3")
        ids = []
        for state in ("downloading", "queued", "resolving"):
            task = DownloadTask(f"https://example.test/{state}.bin", str(self.data / "dl"), id=f"task-{state}")
            task.state, task.completed_bytes = state, 5_000
            store.save(task)
            ids.append(task.id)
        store.close()
        relaunched = EngineService(self.data)
        try:
            for task_id in ids:
                task = relaunched.store.get(task_id)
                self.assertEqual(task.state, "paused", "nothing starts by itself after a relaunch")
                self.assertEqual(task.completed_bytes, 5_000, "progress is kept")
                self.assertIn("Resume", task.paused_reason)
        finally:
            relaunched.close()

    def test_history_outlives_removing_the_download_and_has_its_own_clear(self):
        service = EngineService(self.data)
        try:
            stored = DownloadTask("https://example.test/done.bin", str(self.data / "dl"), id="task-done")
            stored.state = "downloading"
            service.store.save(stored)
            service._transition(stored, "completed", "TaskCompleted")
            service.dispatch("delete_task", {"id": stored.id})
            history = service.dispatch("history_list", {})
            self.assertEqual([h["id"] for h in history], [stored.id])
            self.assertEqual(history[0]["state"], "completed")
            self.assertEqual(service.dispatch("history_clear", {})["removed"], 1)
            self.assertEqual(service.dispatch("history_list", {}), [])
        finally:
            service.close()

    def test_explore_starts_empty_after_a_launch(self):
        service = EngineService(self.data)
        try:
            service.dispatch("linkgrabber_add", {"text": "https://a.test/x.zip https://b.test/y.zip"})
            self.assertTrue(service.store.list_links())
            service._wipe_explore_on_launch()
            self.assertEqual(service.store.list_links(), [])
        finally:
            service.close()

    def test_explore_wipe_clears_more_than_one_page_including_imported(self):
        service = EngineService(self.data)
        try:
            for index in range(505):
                service.store.save_capture_batch({
                    "batch_id": f"batch-{index}", "request_id": f"request-{index}",
                    "protocol_version": "1", "state": "imported" if index % 2 else "pending",
                })
            service._wipe_explore_on_launch()
            self.assertEqual(service.store.dismiss_all_capture_batches(), 0)
            for index in range(505):
                batch = service.store.get_capture_batch(f"batch-{index}")
                self.assertEqual(batch["state"], "dismissed")
                self.assertTrue(batch["acknowledged"])
        finally:
            service.close()

    def _seed_explore_state(self, data_dir: Path) -> None:
        service = EngineService(data_dir)
        try:
            service.dispatch("linkgrabber_add", {"text": "https://a.test/x.zip https://b.test/y.zip"})
            service.store.save_capture_batch({
                "batch_id": "batch-keep",
                "request_id": "request-keep",
                "protocol_version": "1",
                "state": "pending",
            })
        finally:
            service.close()

    def _run_serve(self, data_dir: Path, env_overrides: dict[str, str]) -> list[dict]:
        base_env = {
            k: v
            for k, v in os.environ.items()
            if k not in {
                "MOSSDL_KEEP_EXPLORE_ON_LAUNCH",
                "MOSSDL_WIPE_EXPLORE_ON_LAUNCH",
                "TRANSFER_DEV_RELOAD",
            }
        }
        base_env.update(env_overrides)
        recorded: list[dict] = []

        def capture_record(*args, **kwargs):
            recorded.append({"args": args, "kwargs": kwargs})
            return 0

        fake_bridge = mock.MagicMock()
        fake_bridge.start.return_value = 0
        fake_bridge.info_path = data_dir / "bridge.json"
        with (
            mock.patch.dict(os.environ, base_env, clear=True),
            mock.patch.object(EngineService, "_refresh_filter_lists_if_due"),
            mock.patch.object(MediaComponents, "initialize"),
            mock.patch("engine.browser_bridge.BrowserBridgeServer", return_value=fake_bridge),
            mock.patch.object(telemetry_bus, "record", side_effect=capture_record),
        ):
            serve(str(data_dir), input_stream=io.StringIO(""), output_stream=io.StringIO())
        return recorded

    def test_serve_wipes_explore_in_production_mode(self):
        prod_dir = self.data / "ai.transfer.manager"
        self._seed_explore_state(prod_dir)
        recorded = self._run_serve(prod_dir, {})

        service = EngineService(prod_dir)
        try:
            self.assertEqual(service.store.list_links(), [])
            self.assertEqual(service.store.get_capture_batch("batch-keep")["state"], "dismissed")
        finally:
            service.close()

        messages = [entry["kwargs"].get("message", "") for entry in recorded]
        self.assertTrue(any("[EXPLORE_WIPED]" in msg for msg in messages), messages)
        self.assertFalse(any("[EXPLORE_PRESERVED]" in msg for msg in messages), messages)

    def test_serve_preserves_explore_in_dev_data_dir_and_env_flags(self):
        cases = [
            ("ai.transfer.manager-dev", {}, "dev_data_dir"),
            ("prod-keep-flag", {"MOSSDL_KEEP_EXPLORE_ON_LAUNCH": "1"}, "MOSSDL_KEEP_EXPLORE_ON_LAUNCH=1"),
            ("prod-reload-flag", {"TRANSFER_DEV_RELOAD": "1"}, "TRANSFER_DEV_RELOAD=1"),
        ]
        for folder_name, env_overrides, expected_reason in cases:
            with self.subTest(folder_name=folder_name, env=env_overrides):
                target_dir = self.data / folder_name
                self._seed_explore_state(target_dir)
                recorded = self._run_serve(target_dir, env_overrides)

                service = EngineService(target_dir)
                try:
                    self.assertEqual(len(service.store.list_links()), 2)
                    self.assertEqual(service.store.get_capture_batch("batch-keep")["state"], "pending")
                finally:
                    service.close()

                preserved = [
                    entry["kwargs"]
                    for entry in recorded
                    if "[EXPLORE_PRESERVED]" in entry["kwargs"].get("message", "")
                ]
                self.assertEqual(len(preserved), 1, recorded)
                self.assertEqual(preserved[0]["context"]["reason"], expected_reason)

    def test_serve_wipe_override_beats_dev_preservation(self):
        dev_dir = self.data / "ai.transfer.manager-dev"
        self._seed_explore_state(dev_dir)
        recorded = self._run_serve(
            dev_dir,
            {
                "MOSSDL_KEEP_EXPLORE_ON_LAUNCH": "1",
                "TRANSFER_DEV_RELOAD": "1",
                "MOSSDL_WIPE_EXPLORE_ON_LAUNCH": "1",
            },
        )

        service = EngineService(dev_dir)
        try:
            self.assertEqual(service.store.list_links(), [])
            self.assertEqual(service.store.get_capture_batch("batch-keep")["state"], "dismissed")
        finally:
            service.close()

        messages = [entry["kwargs"].get("message", "") for entry in recorded]
        self.assertTrue(any("[EXPLORE_WIPED]" in msg for msg in messages), messages)
        self.assertFalse(any("[EXPLORE_PRESERVED]" in msg for msg in messages), messages)


if __name__ == "__main__":
    unittest.main()

"""Regression tests for concrete Stop/Pause and permanent Delete + cache cleanup."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from engine.models import ArchiveJob, DownloadTask
from engine.service import EngineService


class StopAndDeleteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.dl_dir = self.root / "downloads"
        self.dl_dir.mkdir(parents=True, exist_ok=True)
        self.service = EngineService(self.root / "data")
        self.service.store.set_setting("download_directory", str(self.dl_dir))

    def tearDown(self) -> None:
        self.service.close()
        self._tmp.cleanup()

    def test_pause_is_concrete_across_multipart_states_and_blocks_stale_transitions(self) -> None:
        pkg_dir = self.dl_dir / "MyGame"
        pkg_dir.mkdir()
        tasks = []
        for idx, state in enumerate(("downloading", "resolving", "queued", "pending_probe"), start=1):
            t = DownloadTask(
                f"https://example.test/game.part{idx:02d}.rar",
                str(pkg_dir),
                id=f"part-{idx}",
                display_name=f"game.part{idx:02d}.rar",
                state=state,
                package_key="pkg-mygame",
                package_part_number=idx,
            )
            self.service.store.save(t)
            tasks.append(t)

        for t in tasks:
            res = self.service.dispatch("pause_task", {"id": t.id})
            self.assertEqual(res["state"], "paused")

        # A stale background worker attempting to move a paused part back to downloading must be ignored.
        stale = self.service.store.get("part-2")
        self.assertIsNotNone(stale)
        self.service._transition(stale, "downloading", "TaskDownloading")
        self.assertEqual(self.service.store.get("part-2").state, "paused")

    def test_delete_permanently_purges_files_checkpoints_db_and_memory_caches(self) -> None:
        pkg_dir = self.dl_dir / "DeleteMe"
        pkg_dir.mkdir()
        t = DownloadTask(
            "https://example.test/DeleteMe.part01.rar",
            str(pkg_dir),
            id="del-part-1",
            display_name="DeleteMe.part01.rar",
            state="paused",
            package_key="pkg-deleteme",
            package_part_number=1,
        )
        self.service.store.save(t)

        # Populate disk files (final + Rust transfer-core checkpoints + partial/meta).
        final_file = pkg_dir / "DeleteMe.part01.rar"
        cache_files = [
            pkg_dir / "DeleteMe.part01.rar.part",
            pkg_dir / "DeleteMe.part01.rar.part.ranges.json",
            pkg_dir / "DeleteMe.part01.rar.part.ranges.json.tmp",
            pkg_dir / "DeleteMe.part01.rar.ranges.json",
            pkg_dir / "DeleteMe.part01.rar.meta",
            pkg_dir / "DeleteMe.part01.rar.tmp",
        ]
        final_file.write_bytes(b"final-data")
        for cf in cache_files:
            cf.write_bytes(b"cache")

        # Populate DB side-tables & in-memory caches.
        self.service.store.insert_or_get_archive_job(
            ArchiveJob("arch-1", t.id, str(final_file), str(pkg_dir), package_key="pkg-deleteme", state="queued")
        )
        self.service.events.emit("TaskPaused", t.id, {"id": t.id})
        with self.service.store._lock:
            self.service.store.db.execute(
                "INSERT INTO resolution_cache (cache_key, source_url, provider_id, item_id, metadata_json, expires_at, refresh_policy, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ("k1", t.source_url, "generic", "i1", "{}", 9999999999.0, "ttl", 1.0),
            )
            self.service.store.db.commit()
        self.service._provider_continuations[t.id] = {"token": "stale"}
        self.service._live_task_urls[t.id] = "https://cdn.example/signed"
        self.service._queue_waits[t.id] = {"code": "host_cooldown", "label": "cooling down"}
        _, pkey, _ = self.service._task_multipart_info(t)
        self.service._package_autosolve_armed.add(pkey)

        self.service.dispatch("delete_task", {"id": t.id, "delete_files": True})

        # Verify disk files and empty package folder are completely gone.
        self.assertFalse(final_file.exists())
        for cf in cache_files:
            self.assertFalse(cf.exists(), f"leftover cache file: {cf}")
        self.assertFalse(pkg_dir.exists(), "empty package subfolder should be removed")

        # Verify SQLite rows & caches are completely gone (and active archive job was canceled).
        self.assertIsNone(self.service.store.get(t.id))
        jobs = self.service.store.list_archive_jobs(task_id=t.id)
        self.assertTrue(all(j["state"] == "canceled" for j in jobs), jobs)
        with self.service.store._lock:
            rc = self.service.store.db.execute(
                "SELECT COUNT(*) FROM resolution_cache WHERE source_url = ?", (t.source_url,)
            ).fetchone()[0]
        self.assertEqual(rc, 0)

        # Verify in-memory caches are completely evicted.
        self.assertNotIn(t.id, self.service._provider_continuations)
        self.assertNotIn(t.id, self.service._live_task_urls)
        self.assertNotIn(t.id, self.service._queue_waits)
        self.assertNotIn(pkey, self.service._package_autosolve_armed)


if __name__ == "__main__":
    unittest.main()

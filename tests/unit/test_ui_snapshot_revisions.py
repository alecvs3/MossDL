from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from engine.db import TaskStore
from engine.models import DownloadTask
from engine.service import EngineService


class TestUiSnapshotRevisions(unittest.TestCase):
    def test_task_store_indexed_state_and_package_queries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            store = TaskStore(tmp_path / "store.db")
            try:
                t1 = DownloadTask(
                    id="t1",
                    source_url="https://example.com/a.part1.rar",
                    destination=str(tmp_path),
                    state="completed",
                    package_key="pkg-alpha",
                    package_part_number=1,
                )
                t2 = DownloadTask(
                    id="t2",
                    source_url="https://example.com/a.part2.rar",
                    destination=str(tmp_path),
                    state="failed",
                    package_key="pkg-alpha",
                    package_part_number=2,
                )
                t3 = DownloadTask(
                    id="t3",
                    source_url="https://example.com/solo.bin",
                    destination=str(tmp_path),
                    state="completed",
                )
                rev0 = store.tasks_revision
                store.save(t1)
                store.save(t2)
                store.save(t3)
                self.assertGreater(store.tasks_revision, rev0)

                completed = store.list_by_state("completed")
                self.assertEqual({t.id for t in completed}, {"t1", "t3"})

                failed = store.list_by_state("failed")
                self.assertEqual([t.id for t in failed], ["t2"])

                pkg = store.list_by_package_key("pkg-alpha")
                self.assertEqual([t.id for t in pkg], ["t1", "t2"])
                self.assertEqual(store.list_by_package_key("nonexistent"), [])
            finally:
                store.close()

    def test_a_restarted_engine_never_calls_its_state_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sections, known = ["tasks", "linkgrabber"], {}
            for _ in range(2):
                svc = EngineService(Path(tmp))
                try:
                    reply = svc.dispatch("ui_snapshot", {"sections": sections, "known_revisions": known})
                finally:
                    svc.close()
                self.assertEqual([name for name in sections if name not in reply], [])
                self.assertFalse(any(reply["section_revisions"][name].startswith("rs:") for name in sections))
                known = reply["section_revisions"]

    def test_ui_snapshot_sections_and_known_revisions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            svc = EngineService(tmp_path / "data")
            try:
                # Backward compatibility: no sections returns full snapshot with section_revisions.
                full = svc.dispatch("ui_snapshot", {})
                self.assertIn("tasks", full)
                self.assertIn("settings", full)
                self.assertIn("health", full)
                self.assertIn("section_revisions", full)

                # Scoped sections: only requested sections returned.
                sections = ["tasks", "linkgrabber", "routes", "providers", "captcha_pending", "settings"]
                first = svc.dispatch("ui_snapshot", {"sections": sections})
                self.assertTrue(set(sections).issubset(first.keys()))
                self.assertNotIn("health", first)
                revs = first["section_revisions"]
                self.assertTrue(set(sections).issubset(revs.keys()))

                # Unchanged poll: passing known_revisions omits all unchanged sections.
                second = svc.dispatch("ui_snapshot", {"sections": sections, "known_revisions": revs})
                for sec in sections:
                    self.assertNotIn(sec, second)
                self.assertEqual(set(second["unchanged_sections"]), set(sections))

                # Mutating tasks invalidates ONLY tasks.
                svc.store.save(
                    DownloadTask(
                        id="t-delta",
                        source_url="https://example.com/file.bin",
                        destination=str(tmp_path),
                        state="queued",
                    )
                )
                third = svc.dispatch("ui_snapshot", {"sections": sections, "known_revisions": revs})
                self.assertIn("tasks", third)
                self.assertEqual([t["id"] for t in third["tasks"]], ["t-delta"])
                self.assertNotIn("providers", third)
                self.assertNotIn("settings", third)
                self.assertNotIn("routes", third)

                # Live progress update also invalidates tasks without a DB write.
                revs3 = third["section_revisions"]
                svc._live_progress["t-delta"] = {"completed_bytes": 1024, "speed_bytes_per_second": 512.0}
                svc._live_progress_rev += 1
                fourth = svc.dispatch("ui_snapshot", {"sections": sections, "known_revisions": revs3})
                self.assertIn("tasks", fourth)
                self.assertNotIn("settings", fourth)

                # External connection writing an unrelated setting must NOT invalidate tasks.
                revs4 = fourth["section_revisions"]
                other = TaskStore(tmp_path / "data" / "downloads.sqlite3")
                try:
                    other.set_setting("external_probe", True)
                    fifth = svc.dispatch("ui_snapshot", {"sections": ["tasks", "settings"], "known_revisions": revs4})
                    self.assertIn("tasks", fifth["unchanged_sections"])
                    self.assertNotIn("tasks", fifth)
                    self.assertIn("settings", fifth)

                    # External connection writing a task MUST invalidate tasks.
                    other.save(
                        DownloadTask(
                            id="t-ext",
                            source_url="https://example.com/ext.bin",
                            destination=str(tmp_path),
                            state="queued",
                        )
                    )
                    sixth = svc.dispatch(
                        "ui_snapshot",
                        {"sections": ["tasks"], "known_revisions": fifth["section_revisions"]},
                    )
                    self.assertIn("tasks", sixth)
                    self.assertEqual({t["id"] for t in sixth["tasks"]}, {"t-delta", "t-ext"})
                finally:
                    other.close()
            finally:
                svc.close()

    def test_queue_index_eliminates_temp_sort(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = TaskStore(Path(tmp) / "store.db")
            try:
                rows = store.db.execute(
                    "EXPLAIN QUERY PLAN SELECT * FROM tasks ORDER BY queue_id, priority DESC, queue_order, created_at"
                ).fetchall()
                plan = " ".join(str(r[3]) for r in rows)
                self.assertIn("idx_tasks_queue", plan)
                self.assertNotIn("TEMP B-TREE", plan)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()

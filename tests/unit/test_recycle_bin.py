"""Deleting a download with its files moves finished files to the Recycle Bin."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from engine import recycle_bin
from engine.models import DownloadTask
from engine.service import EngineService


class RecycleBinTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)))
        self.binned: list[str] = []
        self.enterContext(mock.patch.object(recycle_bin, "AVAILABLE", True))
        self.enterContext(mock.patch.object(recycle_bin, "_shell_delete", self.shell_delete))
        self.enterContext(mock.patch.object(recycle_bin.time, "sleep"))
        self.service = EngineService(self.folder / "data")
        self.addCleanup(self.service.close)

    def shell_delete(self, paths: list[str]) -> int:
        self.binned += paths
        for path in paths:
            Path(path).unlink()
        return 0

    def finished(self, name: str, state: str = "completed") -> tuple[DownloadTask, Path]:
        path = self.folder / "downloads" / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(b"data")
        path.with_name(name + ".part").write_bytes(b"part")
        task = DownloadTask(source_url=f"https://example.com/{name}", destination=str(path.parent), display_name=name, state=state)
        self.service.store.save(task)
        self.service.store.record_task_file(task.id, str(path), created=True)
        return task, path

    def test_finished_files_go_to_the_bin_and_partials_do_not(self):
        task, path = self.finished("film.mkv")
        answer = self.service.dispatch("delete_task", {"id": task.id, "delete_files": True})
        self.assertEqual(self.binned, [str(path)])
        self.assertFalse(path.with_name("film.mkv.part").exists())
        self.assertTrue(answer["recycled"])
        self.assertNotIn("file_delete_error", answer)

    def test_a_file_the_bin_refuses_is_kept_and_reported(self):
        task, path = self.finished("film.mkv")
        with mock.patch.object(recycle_bin, "_shell_delete", return_value=32) as asked:
            answer = self.service.dispatch("delete_task", {"id": task.id, "delete_files": True})
        self.assertEqual(asked.call_count, 5)
        self.assertTrue(path.exists())
        self.assertIn("1 file(s)", answer["file_delete_error"])

    def test_nothing_is_binned_unless_the_files_were_to_go(self):
        task, path = self.finished("film.mkv", state="paused")
        self.service.dispatch("delete_task", {"id": task.id, "delete_files": False})
        self.assertEqual((self.binned, path.exists()), ([], True))

    def test_a_caller_can_ask_for_permanent_deletion(self):
        task, path = self.finished("film.mkv")
        answer = self.service.dispatch("delete_task", {"id": task.id, "delete_files": True, "recycle": False})
        self.assertEqual((self.binned, path.exists(), answer["recycled"]), ([], False, False))


if __name__ == "__main__":
    unittest.main()

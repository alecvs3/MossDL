"""A download never replaces or deletes a file it did not create."""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from engine.rust_session import find_transfer_core
from engine.service import EngineService

PAYLOAD = b"N" * 3000
DONE = {"completed", "failed", "needs_user", "canceled"}


class _Origin(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args) -> None:
        return

    def _head(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(PAYLOAD)))
        self.end_headers()

    do_HEAD = _head

    def do_GET(self) -> None:  # noqa: N802
        self._head()
        self.wfile.write(PAYLOAD)


@unittest.skipIf(find_transfer_core() is None, "transfer-core binary is not built")
class FileOwnershipTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _Origin)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve() / "downloads"
        self.folder.mkdir()
        self.service = EngineService(Path(temp.name) / "data")
        self.addCleanup(self.service.close)

    def add(self, name: str, **options) -> str:
        url = f"http://127.0.0.1:{self.server.server_port}/{name}"
        return self.service.dispatch("add_task", {"url": url, "destination": str(self.folder), **options})["id"]

    def finish(self, task_id: str):
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            task = self.service.store.get(task_id)
            if task.state in DONE:
                return task
            time.sleep(0.05)
        self.fail(f"task did not finish: {self.service.store.get(task_id).state}")

    def delete(self, task_id: str, *, files: bool = True) -> None:
        self.service.dispatch("delete_task", {"id": task_id, "delete_files": files})

    def test_existing_file_of_another_size_survives(self) -> None:
        for strategy in ("skip", "rename", "prompt"):
            with self.subTest(strategy=strategy):
                mine = self.folder / f"{strategy}.bin"
                mine.write_bytes(b"mine")
                task = self.finish(self.add(mine.name, duplicate_strategy=strategy))
                self.assertEqual(task.state, "completed", task.error)
                self.assertEqual(mine.read_bytes(), b"mine")
                renamed = self.folder / f"{strategy} (1).bin"
                self.assertEqual(renamed.read_bytes(), PAYLOAD)
                self.assertEqual(task.display_name, renamed.name)
                self.delete(task.id)
                self.assertFalse(renamed.exists())
                self.assertEqual(mine.read_bytes(), b"mine")

    def test_overwrite_still_replaces_when_asked(self) -> None:
        mine = self.folder / "replace.bin"
        mine.write_bytes(b"mine")
        task = self.finish(self.add(mine.name, duplicate_strategy="overwrite"))
        self.assertEqual(task.state, "completed", task.error)
        self.assertEqual(mine.read_bytes(), PAYLOAD)

    def test_accepted_existing_file_is_never_deleted(self) -> None:
        mine = self.folder / "same.bin"
        mine.write_bytes(b"U" * len(PAYLOAD))
        task = self.finish(self.add(mine.name))
        self.assertEqual(task.state, "completed", task.error)
        self.delete(task.id)
        self.assertEqual(mine.read_bytes(), b"U" * len(PAYLOAD))

    def test_deleting_an_unstarted_task_keeps_a_file_with_its_name(self) -> None:
        self.service.dispatch("pause_queue", {"id": "default"})
        mine, browser = self.folder / "never.bin", self.folder / "never.bin.crdownload"
        mine.write_bytes(b"mine")
        browser.write_bytes(b"partial")
        self.delete(self.add("never.bin", display_name="never.bin"))
        self.assertTrue(mine.exists())
        self.assertTrue(browser.exists())

    def test_restarting_a_task_reuses_its_own_file(self) -> None:
        task = self.finish(self.add("again.bin"))
        self.service.dispatch("retry_task", {"id": task.id})
        task = self.finish(task.id)
        self.assertEqual(task.state, "completed", task.error)
        self.assertEqual([path.name for path in self.folder.iterdir()], ["again.bin"])

    def test_archive_volume_conflict_asks_instead_of_renaming(self) -> None:
        mine = self.folder / "game.part1.rar"
        mine.write_bytes(b"mine")
        task = self.finish(self.add(mine.name, package_subfolder=False))
        self.assertEqual((task.state, task.user_action), ("needs_user", "destination_conflict"))
        self.assertEqual(mine.read_bytes(), b"mine")

    def test_joining_parts_keeps_an_existing_file(self) -> None:
        mine = self.folder / "video.mkv"
        mine.write_bytes(b"mine")
        for part in ("video.mkv.001", "video.mkv.002"):
            self.assertEqual(self.finish(self.add(part, package_subfolder=False)).state, "completed")
        joined, deadline = self.folder / "video (1).mkv", time.monotonic() + 30
        while not joined.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(joined.read_bytes(), PAYLOAD * 2)
        self.assertEqual(mine.read_bytes(), b"mine")

    def test_package_folder_does_not_clash_with_an_existing_file(self) -> None:
        self.service.dispatch("pause_queue", {"id": "default"})
        mine = self.folder / "clip.mkv"
        mine.write_bytes(b"mine")
        task = self.service.store.get(self.add("clip.mkv.001"))
        self.assertNotEqual(Path(task.destination), mine)
        self.assertEqual(mine.read_bytes(), b"mine")

    def test_delete_ignores_paths_outside_the_folder(self) -> None:
        self.service.dispatch("pause_queue", {"id": "default"})
        outside = self.folder.parent / "outside.txt"
        outside.write_bytes(b"mine")
        for relative in ("../outside.txt", str(outside)):
            with self.subTest(relative=relative):
                task = self.service.store.get(self.add(f"x{len(relative)}.bin"))
                task.state = "completed"
                task.resolved = [_item(relative)]
                self.service._delete_task_files(task, include_final=True)
                self.assertTrue(outside.exists())


def _item(relative: str):
    from engine.models import ResolvedItem

    return ResolvedItem(provider="generic", source_url="http://127.0.0.1/x", display_name="outside.txt",
                        relative_path=relative)


if __name__ == "__main__":
    unittest.main()

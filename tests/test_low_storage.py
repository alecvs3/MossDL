from __future__ import annotations

import errno
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from engine.disk_room import DiskRoom, allocated_bytes
from engine.errors import NeedsUser
from engine.disk_room import DiskRoom, allocated_bytes
from engine.errors import NeedsUser
from engine.limits import DiskReservationLedger, is_local_outcome
from engine.reliability import FailureClass, classify_failure, is_disk_space_error


class LowStorageTests(unittest.TestCase):
    def test_disk_space_error_matches_messages_and_os_codes(self) -> None:
        for error in (
            "not enough free space for task: need 13519921510 bytes",
            "No space left on device",
            "There is not enough space on the disk. (os error 112)",
            "ENOSPC while writing segment",
            OSError(errno.ENOSPC, "disk full"),
        ):
            with self.subTest(error=error):
                self.assertTrue(is_disk_space_error(error))
        self.assertTrue(is_local_outcome(OSError("There is not enough space on the disk. (os error 112)")))
        for error in ("HTTP 503 service unavailable", "connection reset by peer"):
            with self.subTest(error=error):
                self.assertFalse(is_disk_space_error(error))

    def test_low_storage_is_a_destination_failure(self) -> None:
        for error in (
            "not enough free space for task: need 13519921510 bytes "
            "(12402262016 free, 10030260582 reserved by active downloads)",
            OSError(errno.ENOSPC, "No space left on device"),
            "os error 112",
        ):
            with self.subTest(error=error):
                self.assertEqual(classify_failure(error), FailureClass.DESTINATION)

    def test_destination_claim_prevents_mirror_collisions(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            first, second = Path(root) / "game.part1.rar", Path(root) / "game.part2.rar"
            ledger = DiskReservationLedger()
            self.assertIsNone(ledger.claim_destination("task-a", first))
            self.assertIsNone(ledger.claim_destination("task-a", first))
            self.assertEqual(ledger.claim_destination("task-b", first), "task-a")
            self.assertIsNone(ledger.claim_destination("task-b", second))
            if os.path.normcase("A") == "a":
                self.assertEqual(ledger.claim_destination("task-b", Path(root) / "GAME.PART1.RAR"), "task-a")
            ledger.release("task-a")
            self.assertIsNone(ledger.claim_destination("task-b", first))

    def room(self, root: str, free: int, **task: object) -> DiskRoom:
        facts = SimpleNamespace(**{"id": "a", "completed_bytes": 0, "destination": root, "folder_path": None,
                                   "display_name": "film.mkv", "state": "queued", "resolved": [], **task})
        with mock.patch("engine.disk_room.shutil.disk_usage", return_value=SimpleNamespace(free=free)):
            return DiskRoom(DiskReservationLedger(), facts, Path(root), 10)

    def test_a_size_learned_later_is_checked_once(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            room = self.room(root, free=100)
            room.check(0)
            with self.assertRaises(NeedsUser) as stopped:
                room.check(200)
            self.assertEqual(stopped.exception.action, "disk_space")
            self.assertEqual(stopped.exception.challenge["shortfall_bytes"], 110)
            room.check(200)  # the callback goes on until the core has stopped
            self.room(root, free=211).check(200)

    def test_a_preallocated_partial_counts_as_room(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "film.mkv.part").write_bytes(b"x" * 100_000)
            self.assertGreaterEqual(allocated_bytes(Path(root) / "film.mkv.part"), 100_000)
            self.room(root, free=50, completed_bytes=1000).check(90_000)
            with self.assertRaises(NeedsUser):
                self.room(root, free=50, completed_bytes=1000).check(200_000)


if __name__ == "__main__":
    unittest.main()

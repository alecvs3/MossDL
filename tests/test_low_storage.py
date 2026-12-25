from __future__ import annotations

import errno
import os
import tempfile
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()

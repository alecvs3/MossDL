"""Unit tests for concurrent free-space reservation ledger in engine/limits.py."""
from __future__ import annotations

import unittest
from pathlib import Path

from engine.limits import DiskReservationLedger


class DiskReservationLedgerTests(unittest.TestCase):
    def test_concurrent_reservations_prevent_overcommit(self) -> None:
        ledger = DiskReservationLedger()
        dest = Path("C:/downloads") if Path("C:/").exists() else Path("/tmp/downloads")
        # 1,000 free, margin 100, task A wants 500 -> allowed.
        ok_a, other_a = ledger.reserve("a", dest, free_bytes=1_000, required_bytes=500, margin_bytes=100)
        self.assertTrue(ok_a)
        self.assertEqual(other_a, 0)

        # Task B wants 500 -> blocked because 500 + 500 + 100 > 1,000.
        ok_b, other_b = ledger.reserve("b", dest, free_bytes=1_000, required_bytes=500, margin_bytes=100)
        self.assertFalse(ok_b)
        self.assertEqual(other_b, 500)

        # Once task A writes 250 bytes, task B fits (250 + 500 + 100 = 850 <= 1,000).
        ledger.update_written("a", total_bytes=500, written_bytes=250)
        ok_b2, other_b2 = ledger.reserve("b", dest, free_bytes=1_000, required_bytes=500, margin_bytes=100)
        self.assertTrue(ok_b2)
        self.assertEqual(other_b2, 250)

        # Release removes reservation cleanly.
        ledger.release("a")
        self.assertEqual(ledger.reserved_for(dest), 500)

    def test_unknown_size_does_not_reserve_or_block(self) -> None:
        ledger = DiskReservationLedger()
        dest = Path("C:/downloads") if Path("C:/").exists() else Path("/tmp/downloads")
        ok, other = ledger.reserve("live", dest, free_bytes=50, required_bytes=0, margin_bytes=100)
        self.assertTrue(ok)
        self.assertEqual(other, 0)
        self.assertEqual(ledger.reserved_for(dest), 0)

    def test_rereserve_same_task_does_not_double_count(self) -> None:
        ledger = DiskReservationLedger()
        dest = Path("C:/downloads") if Path("C:/").exists() else Path("/tmp/downloads")
        ok1, _ = ledger.reserve("a", dest, free_bytes=1_000, required_bytes=600, margin_bytes=100)
        self.assertTrue(ok1)
        ok2, other2 = ledger.reserve("a", dest, free_bytes=1_000, required_bytes=400, margin_bytes=100)
        self.assertTrue(ok2)
        self.assertEqual(other2, 0)
        self.assertEqual(ledger.reserved_for(dest), 400)


if __name__ == "__main__":
    unittest.main()

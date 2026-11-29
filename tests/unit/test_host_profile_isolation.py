"""Host limits learned in one data folder never throttle another."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from engine.concurrency_auditor import HostConcurrencyAuditor  # noqa: E402


class _EmptyStore:
    def list_host_concurrency_profiles(self):
        return []


class HostProfileIsolationTests(unittest.TestCase):
    def test_profiles_follow_the_data_folder(self):
        with TemporaryDirectory() as first, TemporaryDirectory() as second:
            (Path(first) / "host_concurrency_profiles.json").write_text(json.dumps(
                {"127.0.0.1": {"verified_ceiling": 1, "denied_at_ceiling": 2}}), encoding="utf-8")
            auditor = HostConcurrencyAuditor(log_path=Path(first) / "audit.jsonl")
            auditor.attach_store(_EmptyStore(), Path(first))
            self.assertEqual(auditor.get_profile("127.0.0.1").denied_at_ceiling, 2)

            # A fresh data folder (new install, benchmark run) starts clean.
            auditor.attach_store(_EmptyStore(), Path(second))
            self.assertIsNone(auditor.get_profile("127.0.0.1").denied_at_ceiling)
            self.assertEqual(auditor.profiles_path, Path(second) / "host_concurrency_profiles.json")


if __name__ == "__main__":
    unittest.main()

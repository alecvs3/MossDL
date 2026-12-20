"""Verify EngineService boot loads persisted host concurrency profiles exactly once."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from engine.concurrency_auditor import concurrency_auditor  # noqa: E402
from engine.service import EngineService  # noqa: E402


class BootProfilesTests(unittest.TestCase):
    def test_engine_init_loads_persisted_profiles_once(self) -> None:
        with TemporaryDirectory() as tmp:
            with mock.patch.object(
                concurrency_auditor,
                "load_persisted_profiles",
                wraps=concurrency_auditor.load_persisted_profiles,
            ) as spy:
                service = EngineService(Path(tmp))
                try:
                    self.assertEqual(spy.call_count, 1)
                finally:
                    service.close()


if __name__ == "__main__":
    unittest.main()

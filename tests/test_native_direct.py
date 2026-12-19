"""A lazy Python startup must leave native workers alone."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from engine.db import TaskStore
from engine.models import DownloadTask
from engine.service import EngineService


class NativeDirectTests(unittest.TestCase):
    @patch.dict(os.environ, {"TRANSFER_MANAGED_BY_RUST_CONTROL_PLANE": "1"})
    def test_lazy_start_preserves_native_worker_and_recovers_other_tasks(self):
        with tempfile.TemporaryDirectory() as root:
            store = TaskStore(Path(root) / "downloads.sqlite3")
            try:
                for backend in ("rust-direct", "other"):
                    store.save(DownloadTask("https://example.test/file.bin", root,
                                            id=backend, backend=backend, state="downloading"))
            finally:
                store.close()
            service = EngineService(root)
            try:
                self.assertEqual(service.store.get("rust-direct").state, "downloading")
                self.assertEqual(service.store.get("other").state, "paused")
            finally:
                service.close()

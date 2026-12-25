"""The check behind choosing a download folder really tries to save a file there."""
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine import paths
from engine.service import EngineService


class SaveFolderCheckTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.folder = self.base / "picked"
        self.folder.mkdir()

    def check(self):
        return paths.validate_save_directory(str(self.folder), self.base)

    def test_a_usable_folder_passes_and_stays_empty(self):
        result = self.check()
        self.assertTrue(result["valid"], result)
        self.assertEqual(result["path"], str(self.folder))
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_a_refused_write_makes_the_folder_unusable(self):
        with mock.patch.object(paths.os, "open", side_effect=PermissionError(13, "Permission denied")):
            result = self.check()
        self.assertFalse(result["valid"])
        self.assertIn("not writable", result["error"])
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_nothing_is_left_behind_when_writing_fails_halfway(self):
        with mock.patch.object(paths.os, "write", side_effect=OSError(28, "No space left on device")):
            result = self.check()
        self.assertFalse(result["valid"])
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_a_folder_that_really_refuses_writes(self):
        if os.name == "nt":
            # The owner may deny writing without admin rights; os.access does not notice.
            subprocess.run(["icacls", str(self.folder), "/deny", "*S-1-1-0:(WD)"], check=True, capture_output=True)
            self.addCleanup(subprocess.run, ["icacls", str(self.folder), "/remove:d", "*S-1-1-0"],
                            check=True, capture_output=True)
            self.assertTrue(paths.validate_directory(str(self.folder), self.base)["valid"])
        elif os.geteuid() == 0:
            self.skipTest("root may write everywhere")
        else:
            self.folder.chmod(0o500)
            self.addCleanup(self.folder.chmod, 0o700)
        self.assertFalse(self.check()["valid"])
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_a_folder_that_does_not_answer_is_not_waited_for(self):
        release, real_open = threading.Event(), os.open

        def slow_open(*args, **kwargs):
            release.wait(10)
            return real_open(*args, **kwargs)

        with mock.patch.object(paths, "WRITE_TEST_SECONDS", 0.1), mock.patch.object(paths.os, "open", slow_open):
            started = time.monotonic()
            result = self.check()
            self.assertLess(time.monotonic() - started, 5)
            self.assertTrue(result["valid"], "no answer is not a refusal")
            release.set()
            for worker in threading.enumerate():
                if worker.name == "folder-write-test":
                    worker.join(10)
        self.assertEqual(list(self.folder.iterdir()), [], "a late answer cleans up too")

    def test_only_the_picking_call_writes(self):
        service = EngineService(str(self.base / "data"))
        self.addCleanup(service.close)
        refused = OSError(13, "Permission denied")
        with mock.patch.object(paths, "_try_saving", side_effect=refused) as probe:
            picked = service.dispatch("validate_download_directory", {"directory": str(self.folder)})
            self.assertFalse(picked["valid"])
            self.assertEqual(probe.call_count, 1)
            self.assertTrue(service.dispatch("get_download_directory", {})["valid"])
            self.assertTrue(paths.validate_directory(str(self.folder), self.base)["valid"])
            self.assertEqual(probe.call_count, 1)


if __name__ == "__main__":
    unittest.main()

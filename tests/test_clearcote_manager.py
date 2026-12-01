"""Tests for fast disk-backed Clearcote status detection and cache invalidation."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from engine import clearcote_manager as cm


class ClearcoteManagerFastStatusTests(unittest.TestCase):
    def setUp(self) -> None:
        cm._VERIFIED_EXE_CACHE.clear()

    def tearDown(self) -> None:
        cm._VERIFIED_EXE_CACHE.clear()

    def test_fast_status_uses_chromium_manifest_without_spawning_patchright(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            chrome = root / ("chrome.exe" if sys.platform == "win32" else "chrome")
            chrome.write_bytes(b"MZ" + b"\x00" * 4096)
            if sys.platform != "win32":
                os.chmod(chrome, 0o755)
            (root / "149.0.7827.114.manifest").write_text("<assembly/>", encoding="utf-8")

            with mock.patch.dict(os.environ, {"CLEARCOTE_DIR": str(root)}), \
                 mock.patch.object(cm, "DEFAULT_INSTALL_DIR", root), \
                 mock.patch.dict(sys.modules, {"patchright": None, "patchright.sync_api": None}):
                t0 = time.perf_counter()
                status = cm.get_clearcote_status()
                elapsed_ms = (time.perf_counter() - t0) * 1000.0

                self.assertTrue(status["installed"])
                self.assertTrue(status["can_run"])
                self.assertEqual(status["version"], "149.0.7827.114")
                self.assertLess(elapsed_ms, 500.0)

                manifest_file = root / cm._MANIFEST_NAME
                self.assertTrue(manifest_file.is_file())
                saved = json.loads(manifest_file.read_text(encoding="utf-8"))
                self.assertEqual(saved["version"], "149.0.7827.114")
                self.assertEqual(saved["exe_size"], chrome.stat().st_size)

                cm._VERIFIED_EXE_CACHE.clear()
                status2 = cm.get_clearcote_status()
                self.assertEqual(status2, status)

    def test_status_manifest_invalidates_when_binary_changes_and_on_uninstall(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            chrome = root / ("chrome.exe" if sys.platform == "win32" else "chrome")
            chrome.write_bytes(b"MZ" + b"\x00" * 1024)
            if sys.platform != "win32":
                os.chmod(chrome, 0o755)
            (root / "148.0.1.2.manifest").write_text("<assembly/>", encoding="utf-8")

            with mock.patch.dict(os.environ, {"CLEARCOTE_DIR": str(root)}), \
                 mock.patch.object(cm, "DEFAULT_INSTALL_DIR", root):
                first = cm.get_clearcote_status()
                self.assertEqual(first["version"], "148.0.1.2")

                (root / "148.0.1.2.manifest").unlink()
                (root / "150.0.9.1.manifest").write_text("<assembly/>", encoding="utf-8")
                chrome.write_bytes(b"MZ" + b"\x00" * 8192)

                second = cm.get_clearcote_status()
                self.assertEqual(second["version"], "150.0.9.1")

                self.assertTrue(cm.uninstall_clearcote())
                after = cm.get_clearcote_status()
                self.assertFalse(after["installed"])
                self.assertFalse(after["can_run"])


if __name__ == "__main__":
    unittest.main()

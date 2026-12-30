"""Tests for fast disk-backed Clearcote status detection and cache invalidation."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tempfile
import time
import unittest
import zipfile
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
                 mock.patch.dict(sys.modules, {"patchright": None, "patchright.sync_api": None}), \
                 mock.patch("subprocess.Popen", side_effect=AssertionError("asking for the status started a program")) as started:
                status = cm.get_clearcote_status()

                self.assertTrue(status["installed"])
                self.assertTrue(status["can_run"])
                self.assertEqual(status["version"], "149.0.7827.114")
                started.assert_not_called()

                manifest_file = root / cm._MANIFEST_NAME
                self.assertTrue(manifest_file.is_file())
                saved = json.loads(manifest_file.read_text(encoding="utf-8"))
                self.assertEqual(saved["version"], "149.0.7827.114")
                self.assertEqual(saved["exe_size"], chrome.stat().st_size)
                self.assertEqual(status["verification"], "discovered")
                self.assertNotIn("verified_at", saved)
                # A manifest from before the fix is not proof of a launch.
                saved.pop("verification")
                saved["verified_at"] = time.time()
                manifest_file.write_text(json.dumps(saved), encoding="utf-8")

                cm._VERIFIED_EXE_CACHE.clear()
                status2 = cm.get_clearcote_status()
                self.assertEqual(status2, status)

    def test_failed_launch_replaces_cached_success_and_allows_retry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "chrome.exe"
            exe.write_bytes(b"test")
            api = mock.MagicMock()
            launch = api.sync_playwright.return_value.__enter__.return_value.chromium.launch
            launch.return_value.version = "151.0.0.1"
            with mock.patch.object(cm, "get_clearcote_executable", return_value=exe), \
                 mock.patch.object(cm, "ensure_env_node_path"), \
                 mock.patch.dict(sys.modules, {"patchright.sync_api": api}):
                verified = cm.get_clearcote_status(deep_verify=True)
                self.assertTrue(verified["can_run"])
                launch.side_effect = RuntimeError("browser failed to start")
                with self.assertLogs(cm.logger, level="WARNING"):
                    failed = cm.get_clearcote_status(deep_verify=True)
                self.assertFalse(failed["can_run"])
                self.assertFalse(failed["installed"])
                self.assertEqual(failed["verification"], "failed")
                self.assertEqual(cm.get_clearcote_status(), failed)
                cm._VERIFIED_EXE_CACHE.clear()
                self.assertEqual(cm.get_clearcote_status(), failed)
                manifest = json.loads((exe.parent / cm._MANIFEST_NAME).read_text(encoding="utf-8"))
                self.assertNotIn("verified_at", manifest)
                launch.side_effect = None
                self.assertEqual(cm.get_clearcote_status(deep_verify=True), verified)
                cm._VERIFIED_EXE_CACHE.clear()
                self.assertEqual(cm.get_clearcote_status()["verification"], "verified")
                self.assertEqual(launch.call_count, 3)

    @staticmethod
    def _github(digest: str | None = "right"):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("resources.pak", b"browser files")
        body = archive.getvalue()
        asset = {"name": "test-windows-x64.zip", "browser_download_url": "https://example.invalid/test.zip", "size": len(body)}
        if digest:
            asset["digest"] = "sha256:" + (hashlib.sha256(body).hexdigest() if digest == "right" else "0" * 64)

        def urlopen(request, timeout=None):
            reply = io.BytesIO(body if request.full_url.endswith("test.zip") else json.dumps({"assets": [asset]}).encode())
            reply.headers = {}
            return reply

        return urlopen

    def test_a_browser_without_the_published_checksum_is_never_unpacked(self) -> None:
        for digest, reason in (("wrong", "SHA-256 mismatch"), (None, "published no checksum")):
            with self.subTest(digest), tempfile.TemporaryDirectory() as tmp, \
                 mock.patch.object(cm, "DEFAULT_INSTALL_DIR", Path(tmp)), \
                 mock.patch.object(cm, "get_fresh_sandbox_root", return_value=None), \
                 mock.patch.object(sys, "platform", "win32"), \
                 mock.patch("engine.route_http.urlopen", side_effect=self._github(digest)):
                with self.assertRaisesRegex(RuntimeError, reason):
                    cm.install_clearcote()
                self.assertEqual(list(Path(tmp).rglob("*.pak")) + list(Path(tmp).rglob("*.zip")), [])

    def test_install_job_never_reports_success_when_launch_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / "chrome.exe"
            exe.write_bytes(b"test")
            api = mock.MagicMock()
            api.sync_playwright.return_value.__enter__.return_value.chromium.launch.side_effect = RuntimeError("failed")
            with mock.patch.object(cm, "DEFAULT_INSTALL_DIR", root), \
                 mock.patch.object(cm, "get_clearcote_executable", return_value=exe), \
                 mock.patch.object(cm, "get_fresh_sandbox_root", return_value=None), \
                 mock.patch.object(cm, "ensure_env_node_path", return_value="node"), \
                 mock.patch("engine.route_http.urlopen", side_effect=self._github()), \
                 mock.patch.dict(sys.modules, {"patchright.sync_api": api}), \
                 mock.patch.object(sys, "platform", "win32"), \
                 self.assertLogs(cm.logger, level="WARNING"):
                job = cm.InstallJob()
                job._run()
                result = job.snapshot()
                self.assertIn("verification launch failed", result["error"])
                self.assertLess(result["percent"], 100)
                self.assertIsNone(result["status"])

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

    def test_stripped_members_omit_clearcote_lab_and_keep_chrome(self) -> None:
        self.assertTrue(cm.is_clearcote_stripped_member("clearcote/clearcote_lab.exe"))
        self.assertTrue(cm.is_clearcote_stripped_member("clearcote/clearcote_lab"))
        self.assertTrue(cm.is_clearcote_stripped_member("clearcote/locales/fr.pak"))
        self.assertFalse(cm.is_clearcote_stripped_member("clearcote/locales/en-US.pak"))
        self.assertFalse(cm.is_clearcote_stripped_member("clearcote/chrome.exe"))

    def test_clearcote_launch_args_never_include_fingerprint_unsafe_flags(self) -> None:
        from engine.browser_solver import CLEARCOTE_LAUNCH_ARGS

        forbidden = {"--disable-gpu", "--single-process", "--enable-automation", "--headless=old"}
        for flag in forbidden:
            self.assertNotIn(flag, CLEARCOTE_LAUNCH_ARGS)
        self.assertIn("--no-sandbox", CLEARCOTE_LAUNCH_ARGS)
        self.assertIn("--disable-background-networking", CLEARCOTE_LAUNCH_ARGS)


if __name__ == "__main__":
    unittest.main()

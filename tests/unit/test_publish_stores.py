"""Unit tests for browser_extension/scripts/publish_stores.py."""
from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "browser_extension" / "scripts" / "publish_stores.py"
SPEC = importlib.util.spec_from_file_location("publish_stores", SCRIPT)
assert SPEC and SPEC.loader
publish_stores = importlib.util.module_from_spec(SPEC)
sys.modules["publish_stores"] = publish_stores
SPEC.loader.exec_module(publish_stores)


class PublishStoresTests(unittest.TestCase):
    def _make_tree(self, base: Path, ext_version: str = "0.3.3", app_version: str = "0.3.3") -> Path:
        ext = base / "browser_extension"
        (ext / "release").mkdir(parents=True)
        (ext / "build" / "firefox").mkdir(parents=True)
        (base / "src-tauri").mkdir(parents=True)
        (ext / "build.config.json").write_text(json.dumps({"extension_version": ext_version}), encoding="utf-8")
        (ext / "package.json").write_text(json.dumps({"version": ext_version}), encoding="utf-8")
        (ext / "manifest.chrome.json").write_text(json.dumps({"version": ext_version}), encoding="utf-8")
        (ext / "manifest.firefox.json").write_text(json.dumps({"version": ext_version}), encoding="utf-8")
        (base / "src-tauri" / "tauri.conf.json").write_text(json.dumps({"version": app_version}), encoding="utf-8")
        (ext / "release" / f"mossdl-chrome-{ext_version}.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        (ext / "release" / f"mossdl-reviewer-source-{ext_version}.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        return ext

    def test_verify_version_sync_is_decoupled_from_desktop_app(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ext = self._make_tree(Path(tmp), ext_version="0.3.3", app_version="0.3.9")
            self.assertEqual(publish_stores.verify_version_sync(ext), "0.3.3")
            self.assertEqual(publish_stores.verify_version_sync(ext, "v0.3.3"), "0.3.3")

    def test_verify_version_sync_fails_on_internal_extension_drift(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ext = self._make_tree(Path(tmp), "0.3.3")
            (ext / "manifest.firefox.json").write_text(json.dumps({"version": "0.3.2"}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "version mismatch"):
                publish_stores.verify_version_sync(ext)

    def test_verify_version_sync_fails_on_expected_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ext = self._make_tree(Path(tmp), "0.3.3")
            with self.assertRaisesRegex(ValueError, "does not match expected"):
                publish_stores.verify_version_sync(ext, "v0.3.4")

    def test_semver_comparison(self) -> None:
        self.assertTrue(publish_stores.is_version_submitted("0.3.3", "0.3.3"))
        self.assertTrue(publish_stores.is_version_submitted("0.10.0", "0.3.3"))
        self.assertFalse(publish_stores.is_version_submitted("0.3.2", "0.3.3"))
        self.assertFalse(publish_stores.is_version_submitted(None, "0.3.3"))

    def test_check_publish_needed_skips_when_stores_current(self) -> None:
        env = {
            "CWS_CLIENT_ID": "id",
            "CWS_CLIENT_SECRET": "sec",
            "CWS_REFRESH_TOKEN": "tok",
            "CWS_EXTENSION_ID": "ext",
            "CWS_PUBLISHER_ID": "publisher",
            "WEB_EXT_API_KEY": "key",
            "WEB_EXT_API_SECRET": "sec",
        }
        with (
            mock.patch.object(publish_stores, "get_chrome_draft_version", return_value="0.3.3"),
            mock.patch.object(publish_stores, "get_firefox_latest_version", return_value="0.3.3"),
        ):
            self.assertEqual(
                publish_stores.check_publish_needed("0.3.3", env),
                {"chrome": "already_submitted", "firefox": "already_submitted"},
            )
            self.assertEqual(
                publish_stores.check_publish_needed("0.3.4", env),
                {"chrome": "needed", "firefox": "needed"},
            )
            self.assertEqual(
                publish_stores.check_publish_needed("0.3.3", env, force=True),
                {"chrome": "needed", "firefox": "needed"},
            )

    def test_missing_credentials_skips_explicitly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ext = self._make_tree(Path(tmp))
            self.assertEqual(publish_stores.publish_chrome("0.3.3", {}, ext_root=ext), "skipped_missing_credentials")
            self.assertEqual(publish_stores.publish_firefox("0.3.3", {}, ext_root=ext), "skipped_missing_credentials")

    def test_dry_run_validates_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ext = self._make_tree(Path(tmp))
            env = {
                "CWS_CLIENT_ID": "id",
                "CWS_CLIENT_SECRET": "sec",
                "CWS_REFRESH_TOKEN": "tok",
                "CWS_EXTENSION_ID": "ext",
                "CWS_PUBLISHER_ID": "publisher",
                "WEB_EXT_API_KEY": "key",
                "WEB_EXT_API_SECRET": "sec",
            }
            self.assertEqual(publish_stores.publish_chrome("0.3.3", env, ext_root=ext, dry_run=True), "dry_run")
            self.assertEqual(publish_stores.publish_firefox("0.3.3", env, ext_root=ext, dry_run=True), "dry_run")

    def test_repo_extension_versions_are_in_sync(self) -> None:
        self.assertTrue(publish_stores.verify_version_sync())

    def test_chrome_v2_status_checks_live_and_pending_versions(self) -> None:
        env = {"CWS_PUBLISHER_ID": "publisher", "CWS_EXTENSION_ID": "ext"}
        status = {
            "publishedItemRevisionStatus": {"state": "PUBLISHED", "distributionChannels": [{"crxVersion": "0.4.0"}]},
            "submittedItemRevisionStatus": {"state": "PENDING_REVIEW", "distributionChannels": [{"crxVersion": "0.5.0"}]},
        }
        with mock.patch.object(publish_stores.urllib.request, "urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value.read.return_value = json.dumps(status).encode()
            self.assertEqual(publish_stores.get_chrome_draft_version(env, token="test"), "0.5.0")
            request = urlopen.call_args.args[0]
            self.assertEqual(request.full_url, "https://chromewebstore.googleapis.com/v2/publishers/publisher/items/ext:fetchStatus")
            status["submittedItemRevisionStatus"]["state"] = "REJECTED"
            urlopen.return_value.__enter__.return_value.read.return_value = json.dumps(status).encode()
            self.assertEqual(publish_stores.get_chrome_draft_version(env, token="test"), "0.4.0")

    def test_chrome_v2_upload_polls_then_publishes(self) -> None:
        env = dict.fromkeys(publish_stores.CWS_REQUIRED, "test")
        with tempfile.TemporaryDirectory() as tmp:
            ext = self._make_tree(Path(tmp))
            responses = [
                {"uploadState": "IN_PROGRESS"},
                {"lastAsyncUploadState": "SUCCEEDED"},
                {"state": "PENDING_REVIEW"},
            ]
            with (
                mock.patch.object(publish_stores, "_cws_access_token", return_value="token"),
                mock.patch.object(publish_stores.time, "sleep"),
                mock.patch.object(publish_stores.urllib.request, "urlopen") as urlopen,
            ):
                urlopen.return_value.__enter__.return_value.read.side_effect = [json.dumps(r).encode() for r in responses]
                self.assertEqual(publish_stores.publish_chrome("0.3.3", env, ext_root=ext, force=True), "published")
                requests = [call.args[0] for call in urlopen.call_args_list]
                self.assertEqual([request.get_method() for request in requests], ["POST", "GET", "POST"])
                self.assertTrue(requests[0].full_url.endswith("/publishers/test/items/test:upload"))
                self.assertTrue(requests[2].full_url.endswith("/publishers/test/items/test:publish"))


if __name__ == "__main__":
    unittest.main()

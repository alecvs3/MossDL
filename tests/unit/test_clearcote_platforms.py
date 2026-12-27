from __future__ import annotations

import io
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from engine import clearcote_manager


class TestClearcotePlatforms(unittest.TestCase):
    def test_platform_support_hides_macos_intel_only(self) -> None:
        self.assertEqual(clearcote_manager.is_clearcote_platform_supported("win32", "AMD64"), (True, None))
        self.assertEqual(clearcote_manager.is_clearcote_platform_supported("linux", "x86_64"), (True, None))
        self.assertEqual(clearcote_manager.is_clearcote_platform_supported("linux", "aarch64"), (True, None))
        self.assertEqual(clearcote_manager.is_clearcote_platform_supported("darwin", "arm64"), (True, None))
        supported, reason = clearcote_manager.is_clearcote_platform_supported("darwin", "x86_64")
        self.assertFalse(supported)
        self.assertTrue(reason and "Intel" in reason)

    def test_resolve_clearcote_asset_matches_linux_tar_xz_and_ignores_checksum_files(self) -> None:
        latest_release = {
            "tag_name": "v0.1.0-pre.27",
            "assets": [
                {
                    "name": "clearcote-158.0.8127.107-linux-x64.tar.xz.sha256",
                    "browser_download_url": "https://example.invalid/sha",
                    "digest": "sha256:0000",
                },
                {
                    "name": "clearcote-158.0.8127.107-linux-x64.tar.xz",
                    "browser_download_url": "https://example.invalid/linux.tar.xz",
                    "digest": "sha256:abcd",
                },
            ],
        }
        with mock.patch("engine.clearcote_manager._fetch_github_json", return_value=latest_release):
            resolved = clearcote_manager._resolve_clearcote_asset(("linux-x64",))
        self.assertEqual(
            resolved,
            ("https://example.invalid/linux.tar.xz", "clearcote-158.0.8127.107-linux-x64.tar.xz", "sha256:abcd"),
        )

    def test_resolve_clearcote_asset_falls_back_to_recent_or_pinned_release_for_macos_arm64(self) -> None:
        latest_release = {
            "tag_name": "v0.1.0-pre.27",
            "assets": [
                {"name": "clearcote-158.0.8127.107-linux-x64.tar.xz", "browser_download_url": "https://example.invalid/lin", "digest": "sha256:1"},
            ],
        }
        pinned_release = {
            "tag_name": "v0.1.0-pre.24",
            "assets": [
                {
                    "name": "clearcote-150.0.7871.114-macos-arm64.zip",
                    "browser_download_url": "https://example.invalid/mac-arm64.zip",
                    "digest": "sha256:beef",
                },
            ],
        }

        def fake_fetch(url: str):
            if url.endswith("/releases/latest"):
                return latest_release
            if "/releases?per_page=" in url:
                return [latest_release]
            if url.endswith(f"/releases/tags/{clearcote_manager.CLEARCOTE_MACOS_ARM64_FALLBACK_TAG}"):
                return pinned_release
            raise AssertionError(f"Unexpected URL: {url}")

        with mock.patch("engine.clearcote_manager._fetch_github_json", side_effect=fake_fetch):
            resolved = clearcote_manager._resolve_clearcote_asset(("macos-arm64",), is_macos_arm64=True)
        self.assertEqual(
            resolved,
            ("https://example.invalid/mac-arm64.zip", "clearcote-150.0.7871.114-macos-arm64.zip", "sha256:beef"),
        )

    def test_extract_clearcote_tar_xz_strips_locales_and_blocks_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "clearcote-linux-x64.tar.xz"
            out = root / "out"
            out.mkdir()

            with tarfile.open(archive, "w:xz") as tf:
                for name, data in (
                    ("clearcote/chrome", b"binary-stub"),
                    ("clearcote/locales/en-US.pak", b"en-pak"),
                    ("clearcote/locales/fr.pak", b"fr-pak"),
                ):
                    info = tarfile.TarInfo(name=name)
                    info.size = len(data)
                    info.mode = 0o755
                    tf.addfile(info, io.BytesIO(data))

            clearcote_manager._extract_clearcote_archive(archive, out)
            self.assertEqual((out / "clearcote" / "chrome").read_bytes(), b"binary-stub")
            self.assertTrue((out / "clearcote" / "locales" / "en-US.pak").is_file())
            self.assertFalse((out / "clearcote" / "locales" / "fr.pak").exists())

            bad_archive = root / "evil.tar.xz"
            with tarfile.open(bad_archive, "w:xz") as tf:
                info = tarfile.TarInfo(name="../escape.txt")
                info.size = 4
                tf.addfile(info, io.BytesIO(b"nope"))
            with self.assertRaises(ValueError):
                clearcote_manager._extract_clearcote_archive(bad_archive, out)


if __name__ == "__main__":
    unittest.main()

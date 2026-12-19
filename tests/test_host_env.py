"""Unit tests for Linux AppImage / PyInstaller host-process env sanitization."""

from __future__ import annotations

import unittest
from unittest import mock

from engine.platform import host_subprocess_env, open_external_url


class HostEnvTests(unittest.TestCase):
    def test_appimage_env_strips_appdir_entries_and_overrides(self) -> None:
        raw = {
            "APPIMAGE": "/home/alice/MossDL.AppImage",
            "APPDIR": "/tmp/.mount_MossDL999",
            "LD_LIBRARY_PATH": "/tmp/.mount_MossDL999/usr/lib:/opt/custom/lib",
            "LD_PRELOAD": "/tmp/.mount_MossDL999/usr/lib/libfoo.so",
            "PATH": "/tmp/.mount_MossDL999/usr/bin:/usr/local/bin:/usr/bin",
            "XDG_DATA_DIRS": "/tmp/.mount_MossDL999/usr/share:/usr/share",
            "GIO_EXTRA_MODULES": "/tmp/.mount_MossDL999/usr/lib/gio/modules",
            "GDK_PIXBUF_MODULE_FILE": "/tmp/.mount_MossDL999/usr/lib/gdk-pixbuf/loaders.cache",
            "GTK_PATH": "/tmp/.mount_MossDL999/usr/lib/gtk-3.0",
            "PYTHONHOME": "/tmp/.mount_MossDL999/usr",
            "HOME": "/home/alice",
        }
        cleaned = host_subprocess_env(raw, platform_name="linux", meipass="")

        self.assertEqual(cleaned["LD_LIBRARY_PATH"], "/opt/custom/lib")
        self.assertEqual(cleaned["PATH"], "/usr/local/bin:/usr/bin")
        self.assertEqual(cleaned["XDG_DATA_DIRS"], "/usr/share")
        self.assertEqual(cleaned["HOME"], "/home/alice")
        for removed in (
            "LD_PRELOAD",
            "GIO_EXTRA_MODULES",
            "GDK_PIXBUF_MODULE_FILE",
            "GTK_PATH",
            "PYTHONHOME",
            "APPIMAGE",
            "APPDIR",
        ):
            self.assertNotIn(removed, cleaned)

    def test_appimage_only_ld_library_path_is_removed(self) -> None:
        raw = {
            "APPDIR": "/tmp/.mount_MossDLabc",
            "LD_LIBRARY_PATH": "/tmp/.mount_MossDLabc/usr/lib:/tmp/.mount_MossDLabc/usr/lib/x86_64-linux-gnu",
        }
        cleaned = host_subprocess_env(raw, platform_name="linux", meipass="")
        self.assertNotIn("LD_LIBRARY_PATH", cleaned)

    def test_pyinstaller_ld_library_path_orig_restored(self) -> None:
        raw = {
            "LD_LIBRARY_PATH": "/tmp/_MEI12345",
            "LD_LIBRARY_PATH_ORIG": "/usr/local/lib",
        }
        cleaned = host_subprocess_env(raw, platform_name="linux", meipass="/tmp/_MEI12345")
        self.assertNotIn("LD_LIBRARY_PATH_ORIG", cleaned)
        self.assertEqual(cleaned["LD_LIBRARY_PATH"], "/usr/local/lib")

    def test_pyinstaller_meipass_stripped_without_orig(self) -> None:
        raw = {
            "LD_LIBRARY_PATH": "/tmp/_MEI12345:/opt/host/lib",
        }
        cleaned = host_subprocess_env(raw, platform_name="linux", meipass="/tmp/_MEI12345")
        self.assertEqual(cleaned["LD_LIBRARY_PATH"], "/opt/host/lib")

    def test_pyinstaller_orig_also_filters_appdir(self) -> None:
        raw = {
            "APPDIR": "/tmp/.mount_MossDLxyz",
            "LD_LIBRARY_PATH": "/tmp/_MEI12345",
            "LD_LIBRARY_PATH_ORIG": "/tmp/.mount_MossDLxyz/usr/lib",
        }
        cleaned = host_subprocess_env(raw, platform_name="linux", meipass="/tmp/_MEI12345")
        self.assertNotIn("LD_LIBRARY_PATH", cleaned)
        self.assertNotIn("LD_LIBRARY_PATH_ORIG", cleaned)

    def test_windows_env_is_unchanged(self) -> None:
        raw = {"PATH": r"C:\Windows\System32", "LD_LIBRARY_PATH": "ignored"}
        cleaned = host_subprocess_env(raw, platform_name="win32")
        self.assertEqual(cleaned, raw)

    def test_open_external_url_uses_sanitized_xdg_open_on_linux(self) -> None:
        with (
            mock.patch("engine.platform.sys.platform", "linux"),
            mock.patch("engine.platform.shutil.which", return_value="/usr/bin/xdg-open"),
            mock.patch("engine.platform.spawn_and_reap") as mock_spawn,
        ):
            self.assertTrue(open_external_url("http://127.0.0.1:9999/captcha/1"))
            mock_spawn.assert_called_once_with(["/usr/bin/xdg-open", "http://127.0.0.1:9999/captcha/1"])


if __name__ == "__main__":
    unittest.main()

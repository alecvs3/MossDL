from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from scripts import finalize_appimage

SAMPLE_DESKTOP = """[Desktop Entry]
Categories=Utility;
Comment=All-in-one download manager for the whole download process.
Exec=MossDL
Icon=MossDL
Name=MossDL
Terminal=false
Type=Application
"""


class TestAppImageMetadata(unittest.TestCase):
    def test_update_info_string_format(self) -> None:
        self.assertEqual(
            finalize_appimage.update_info_string(repo="alecvs3/MossDL", app_name="MossDL", arch_suffix="amd64"),
            "gh-releases-zsync|alecvs3|MossDL|latest|MossDL_*_amd64.AppImage.zsync",
        )

    def test_patch_desktop_entry_adds_dynamic_version_and_is_idempotent(self) -> None:
        patched = finalize_appimage.patch_desktop_entry(SAMPLE_DESKTOP, version="0.5.1")
        finalize_appimage.verify_desktop_entry(patched, version="0.5.1")
        self.assertIn("X-AppImage-Homepage=https://github.com/alecvs3/MossDL", patched)
        self.assertIn("X-AppImage-Name=MossDL", patched)
        self.assertIn("X-AppImage-Version=0.5.1", patched)
        self.assertIn("X-AppImage-Arch=x86_64", patched)
        self.assertIn("X-AppImage-UpdateURL=https://github.com/alecvs3/MossDL", patched)

        # Updating version replaces instead of duplicating keys.
        repatched = finalize_appimage.patch_desktop_entry(patched, version="0.6.0")
        finalize_appimage.verify_desktop_entry(repatched, version="0.6.0")
        self.assertEqual(repatched.count("X-AppImage-Version="), 1)
        self.assertNotIn("0.5.1", repatched)

    def test_patch_desktop_entry_preserves_subsequent_sections(self) -> None:
        with_action = SAMPLE_DESKTOP + "\n[Desktop Action NewWindow]\nName=New Window\nExec=MossDL\n"
        patched = finalize_appimage.patch_desktop_entry(with_action, version="0.5.1")
        finalize_appimage.verify_desktop_entry(patched, version="0.5.1")
        self.assertIn("[Desktop Action NewWindow]", patched)
        self.assertLess(patched.index("X-AppImage-Version=0.5.1"), patched.index("[Desktop Action NewWindow]"))

    def test_verify_appimage_metadata_checks_stub_zsync_and_desktop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            appimage = root / "MossDL_0.5.1_amd64.AppImage"
            upd = finalize_appimage.update_info_string()
            appimage.write_bytes(b"\x7fELF" + b"\x00" * 128 + upd.encode("ascii") + b"\x00" * 64)

            zsync = root / "MossDL_0.5.1_amd64.AppImage.zsync"
            zsync.write_bytes(
                b"zsync: 0.6.2\nFilename: MossDL_0.5.1_amd64.AppImage\n"
                b"URL: MossDL_0.5.1_amd64.AppImage\nBlocksize: 2048\n\n" + b"\x00" * 64
            )

            appdir = root / "AppDir"
            appdir.mkdir()
            (appdir / "MossDL.desktop").write_text(
                finalize_appimage.patch_desktop_entry(SAMPLE_DESKTOP, version="0.5.1"),
                encoding="utf-8",
            )

            finalize_appimage.verify_appimage_metadata(appimage, version="0.5.1", extracted_appdir=appdir)

            # Wrong URL inside .zsync must fail verification.
            zsync.write_bytes(
                b"zsync: 0.6.2\nURL: Wrong_0.5.1_amd64.AppImage\n\n" + b"\x00" * 64
            )
            with self.assertRaises(ValueError):
                finalize_appimage.verify_appimage_metadata(appimage, version="0.5.1", extracted_appdir=appdir)


if __name__ == "__main__":
    unittest.main()

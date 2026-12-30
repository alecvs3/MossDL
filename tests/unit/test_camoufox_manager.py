"""Unit tests for the slim Camoufox manager and packager."""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parents[2]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from engine.camoufox_manager import (  # noqa: E402
    CamoufoxInstallJob,
    extract_slim_camoufox,
    get_camoufox_executable,
    is_stripped_member,
)
from scripts.build_slim_camoufox import build_slim_archive  # noqa: E402


def _wait(job: CamoufoxInstallJob) -> dict:
    deadline = time.monotonic() + 5
    while job.snapshot()["running"] and time.monotonic() < deadline:
        time.sleep(0.01)
    return job.snapshot()


class CamoufoxManagerTests(unittest.TestCase):
    def test_is_stripped_member_filters_bloat_and_keeps_core(self) -> None:
        stripped = [
            "fonts/82__Apple Color Emoji.ttc",
            "camoufox/fonts/PingFang.ttc",
            "addons/UBO/manifest.json",
            "camoufox/addons/UBO/js/background.js",
            "onnxruntime.dll",
            "camoufox/mozinference.dll",
            "desktop-launcher/launcher.exe",
            "gmp-clearkey/0.1/clearkey.dll",
            "notification-helper.exe",
            "private_browsing.exe",
        ]
        kept = [
            "camoufox.exe",
            "xul.dll",
            "omni.ja",
            "browser/omni.ja",
            "camoufox.cfg",
            "version.json",
            "nss3.dll",
            "camoufox/camoufox.exe",
        ]
        for path in stripped:
            self.assertTrue(is_stripped_member(path), f"Expected stripped: {path}")
        for path in kept:
            self.assertFalse(is_stripped_member(path), f"Expected kept: {path}")

    def test_extract_and_repack_slim_camoufox_archive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src_zip = tmp_path / "upstream.zip"
            with zipfile.ZipFile(src_zip, "w") as zf:
                zf.writestr("camoufox.exe", b"MZ-fake-exe")
                zf.writestr("xul.dll", b"fake-xul")
                zf.writestr("browser/omni.ja", b"fake-omni")
                zf.writestr("fonts/PingFang.ttc", b"0" * 4096)
                zf.writestr("addons/UBO/manifest.json", b"{}")
                zf.writestr("onnxruntime.dll", b"0" * 2048)

            out_dir = tmp_path / "unpacked"
            extracted, skipped = extract_slim_camoufox(src_zip, out_dir)
            self.assertEqual((extracted, skipped), (3, 3))
            self.assertTrue((out_dir / "camoufox.exe").is_file())
            self.assertFalse((out_dir / "fonts").exists())
            self.assertFalse((out_dir / "addons").exists())
            self.assertFalse((out_dir / "onnxruntime.dll").exists())

            slim_zip = tmp_path / "camoufox-slim.zip"
            report = build_slim_archive(src_zip, slim_zip)
            self.assertEqual(report["kept_files"], 3)
            self.assertEqual(report["skipped_files"], 3)
            with zipfile.ZipFile(slim_zip, "r") as zf:
                self.assertEqual(sorted(zf.namelist()), ["browser/omni.ja", "camoufox.exe", "xul.dll"])

    def test_get_camoufox_executable_respects_env_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            exe_name = "camoufox.exe" if sys.platform == "win32" else ("camoufox" if sys.platform == "darwin" else "camoufox-bin")
            exe = Path(tmp) / exe_name
            exe.write_bytes(b"fake")
            with patch.dict(os.environ, {"CAMOUFOX_DIR": tmp}):
                found = get_camoufox_executable()
            self.assertEqual(found, exe)

    def test_the_new_name_of_the_project_is_found_first(self) -> None:
        from engine.camoufox_manager import _detect_camoufox_version_fast
        ending = {"win32": ".exe", "darwin": ""}.get(sys.platform, "-bin")
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"CAMOUFOX_DIR": tmp}):
            for name in ("camoufox", "camoucat"):
                exe = Path(tmp) / (name + ending)
                exe.write_bytes(b"fake")
                self.assertEqual(get_camoufox_executable(), exe)
            (Path(tmp) / "application.ini").write_text("[App]\nName=Camoucat\nVersion=159.0-beta.48\n", encoding="utf-8")
            self.assertEqual(_detect_camoufox_version_fast(exe), "159.0-beta.48")

    def test_install_job_reports_progress_and_failure(self) -> None:
        gate, seen = threading.Event(), []

        def fake_install(progress_callback):
            progress_callback(55, "Downloading slim Camoufox")
            seen.append(True)
            gate.wait(2)
            return {"installed": True, "size_mb": 379.9}

        job = CamoufoxInstallJob()
        with patch("engine.camoufox_manager.install_camoufox", fake_install):
            job.start()
            while not seen:
                time.sleep(0.01)
            mid = job.snapshot()
            self.assertEqual((mid["running"], mid["percent"]), (True, 55))
            gate.set()
            done = _wait(job)
        self.assertEqual((done["running"], done["percent"], done["status"]["installed"]), (False, 100, True))

        def broken(progress_callback):
            raise RuntimeError("checksum mismatch")

        job2 = CamoufoxInstallJob()
        with patch("engine.camoufox_manager.install_camoufox", broken):
            job2.start()
            done2 = _wait(job2)
        self.assertFalse(done2["running"])
        self.assertIn("checksum", done2["error"])


if __name__ == "__main__":
    unittest.main()

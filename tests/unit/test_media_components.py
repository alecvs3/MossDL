"""Offline regression tests for private media tools and update recovery."""
import hashlib
import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from engine import media_components as media
from engine.component_download import download_verified
from engine.media_tools import find_ffmpeg


class MediaComponentsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.manager = media.MediaComponents(self.root)
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)

    def test_checks_are_opt_in_and_throttled(self):
        with patch.object(self.manager, "_run") as run, patch.object(media.threading, "Thread") as thread:
            self.manager.initialize()
            thread.assert_not_called()
            self.manager.request({"action": "auto", "enabled": True})
            self.manager.initialize()
            self.manager.state["running"] = False
            self.manager.initialize()
            thread.assert_called_once()
            run.assert_not_called()
            self.assertFalse(self.manager.request({"action": "auto", "enabled": False})["auto"])

    def test_checksum_failure_rejects_download(self):
        response = io.BytesIO(b"incorrect payload")
        response.headers = {}
        target = self.root / "wheel"
        with patch.object(media.route_http, "urlopen", return_value=response), self.assertRaisesRegex(RuntimeError, "SHA-256"):
            download_verified("https://example.org/tool", target, "0" * 64, self.manager._progress)
        self.assertFalse(target.exists())

    def test_private_install_validates_before_replacing_and_respects_custom_path(self):
        self.manager.initialize()
        binary = self.root / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
        binary.write_bytes(b"old")

        def fetch(url, wheel, digest, progress, **kwargs):
            with zipfile.ZipFile(wheel, "w") as archive:
                archive.writestr("imageio_ffmpeg/binaries/ffmpeg-test", b"new")

        with patch.object(media, "download_verified", side_effect=fetch), patch.object(
            media, "ffmpeg_version", side_effect=[None, "9"]
        ), patch.object(media.platform, "machine", return_value="x86_64"):
            with self.assertRaisesRegex(RuntimeError, "version check"):
                self.manager._ffmpeg()
            self.assertEqual(binary.read_bytes(), b"old")
            self.manager._ffmpeg()
        self.assertEqual(binary.read_bytes(), b"new")
        self.assertEqual(find_ffmpeg(), str(binary))
        custom = self.root / "custom"
        custom.touch()
        self.assertEqual(find_ffmpeg(str(custom)), str(custom))

    def test_damaged_update_falls_back(self):
        wheel = self.root / "gallery_dl-999-py3-none-any.whl"
        wheel.write_bytes(b"damaged")
        active = self.root / "active.json"
        active.write_text(json.dumps({"gallery-dl": {
            "file": wheel.name, "version": "999", "sha256": hashlib.sha256(b"original").hexdigest(),
        }}))
        with self.assertLogs(media.log, level="ERROR"):
            media._activate(self.root)
        self.assertNotIn(str(wheel), media.sys.path)
        self.assertFalse(active.exists())

    def test_disallow_external_wheel_hosts(self):
        data = {"info": {"version": "1"}, "urls": [{
            "filename": "gallery_dl-1-py3-none-any.whl", "yanked": False,
            "url": "https://files.pythonhosted.org.example.net/a",
        }]}
        with self.assertRaisesRegex(ValueError, "compatible"):
            media._stage(self.root, "gallery-dl", data, self.manager._progress)

    def test_update_keeps_existing_wheels(self):
        active = self.root / "active.json"
        active.write_text(json.dumps({"gallery-dl": {"version": "2"}}))
        def release(name, *args):
            return {"info": {"version": "3" if name == "yt-dlp" else "2"}}
        with patch.object(media, "_installed", return_value="2"), patch.object(
            media, "_release", side_effect=release
        ), patch.object(media, "_stage", return_value={"version": "3"}):
            self.assertTrue(self.manager._extractors())
        self.assertEqual(set(json.loads(active.read_text())), {"gallery-dl", "yt-dlp"})

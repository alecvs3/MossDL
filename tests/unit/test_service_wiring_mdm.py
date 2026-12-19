"""Integration tests verifying live EngineService RPC wiring for MDM v0.6.0 features."""
from __future__ import annotations

import base64
import tempfile
import unittest
from pathlib import Path

from engine.models import DownloadTask
from engine.service import EngineService, _normalize_input_url


class ServiceMdmWiringTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.service = EngineService(self.data_dir)
        self.service._engine_paused = True

    def tearDown(self) -> None:
        try:
            self.service.close()
        except Exception:
            pass
        self._tmp.cleanup()

    def test_normalize_input_url_unwraps_thunder_links(self) -> None:
        target = "https://example.com/archive.zip"
        wrapped = "thunder://" + base64.b64encode(f"AA{target}ZZ".encode()).decode()
        self.assertEqual(_normalize_input_url(wrapped), target)

    def test_settings_export_preview_and_apply_rpcs(self) -> None:
        exported = self.service.dispatch("settings_export", {})
        self.assertEqual(exported["bundle"]["format"], "mossdl-settings")

        incoming = {
            "format": "mossdl-settings",
            "version": 1,
            "settings": {
                "general": {"maxConcurrent": 12, "futureKey": "keep-safe"},
                "media": {"mediaFfmpegPath": "C:/untrusted/ffmpeg.exe"},
                "futureSection": {"flag": True},
            },
        }
        preview = self.service.dispatch("settings_import_preview", {"bundle": incoming})
        self.assertEqual(preview["unknown_sections"], ["futureSection", "general"])
        by_key = {(d["section"], d["key"]): d for d in preview["diffs"]}
        self.assertFalse(by_key[("media", "mediaFfmpegPath")]["default_checked"])

        # Apply with default selection skips executable path AND unknown keys automatically.
        applied = self.service.dispatch("settings_import_apply", {"bundle": incoming})
        self.assertEqual(applied["settings"]["general"]["maxConcurrent"], 12)
        self.assertNotEqual(applied["settings"]["media"].get("mediaFfmpegPath"), "C:/untrusted/ffmpeg.exe")

    def test_import_links_from_text_and_ef2_and_dedupe(self) -> None:
        existing = self.data_dir / "dl"
        existing.mkdir(parents=True, exist_ok=True)
        task = DownloadTask("https://a.example/old.zip", str(existing), "old.zip", state="completed")
        self.service.store.save(task)

        res = self.service.dispatch("import_links_from_text", {
            "text": "links: https://a.example/old.zip and https://b.example/new.zip",
        })
        self.assertEqual(res["kind"], "text")
        self.assertEqual(res["urls"], ["https://b.example/new.zip"])

        ef2 = self.service.dispatch("import_links_from_text", {
            "text": "<\nhttps://c.example/blob\nfilename: ../ep1.mp4\n>",
        })
        self.assertEqual(ef2["kind"], "ef2")
        self.assertEqual(ef2["entries"][0]["filename"], "ep1.mp4")

    def test_find_and_delete_missing_tasks_drive_safe(self) -> None:
        dl = self.data_dir / "downloads"
        dl.mkdir(parents=True, exist_ok=True)
        present_file = dl / "keep.bin"
        present_file.write_bytes(b"ok")

        t_present = DownloadTask("https://e.example/1", str(dl), "keep.bin", state="completed")
        t_gone = DownloadTask("https://e.example/2", str(dl), "gone.bin", state="completed")
        t_offline = DownloadTask("https://e.example/3", str(self.data_dir / "unplugged_usb"), "far.mkv", state="completed")
        for t in (t_present, t_gone, t_offline):
            self.service.store.save(t)

        found = self.service.dispatch("find_missing_tasks", {})
        self.assertEqual(found["checked"], 3)
        self.assertEqual(found["missing_ids"], [t_gone.id])

        deleted = self.service.dispatch("delete_missing_tasks", {"ids": [t_present.id, t_gone.id, t_offline.id]})
        self.assertEqual(deleted["affected_ids"], [t_gone.id])
        self.assertEqual(deleted["deleted_count"], 1)
        self.assertTrue(present_file.exists())
        self.assertIsNotNone(self.service.store.get(t_present.id))
        self.assertIsNotNone(self.service.store.get(t_offline.id))

    def test_export_and_import_unfinished_bundle_rpc(self) -> None:
        dl = self.data_dir / "downloads"
        dl.mkdir(parents=True, exist_ok=True)
        t = DownloadTask("https://e.example/big.bin", str(dl), "big.bin", state="paused", size=12)
        self.service.store.save(t)
        part = dl / "big.bin.part"
        journal = dl / "big.bin.part.ranges.json"
        bundle = self.data_dir / "big.mossdlpart"
        part.write_bytes(b"hello world!")
        journal.write_text('{"schema":1,"size":12,"ranges":[[0,12]]}', encoding="utf-8")

        out = self.service.dispatch("export_unfinished_bundle", {"task_id": t.id, "bundle_path": str(bundle)})
        self.assertTrue(Path(out["bundle_path"]).is_file())
        restored = self.service.dispatch("import_unfinished_bundle", {
            "bundle_path": str(bundle),
            "filename": "big_copy.bin",
            "destination": str(self.data_dir / "restored"),
        })
        self.assertEqual(Path(restored["part_path"]).read_bytes(), b"hello world!")


if __name__ == "__main__":
    unittest.main()

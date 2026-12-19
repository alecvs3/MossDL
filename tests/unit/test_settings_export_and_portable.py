"""Unit tests for canonical settings export/import/diff and `.mossdlpart` portable bundles."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from engine.portable_part import export_unfinished_bundle, import_unfinished_bundle
from engine.settings_export import (
    apply_selected_diff,
    compute_settings_diff,
    export_settings_text,
    parse_import_bundle,
)


class SettingsExportAndPortableTests(unittest.TestCase):
    def test_settings_export_strips_secrets_preserves_future_and_flags_exec(self) -> None:
        raw = {
            "general": {"maxConcurrent": 4, "apiToken": "SECRET"},
            "media": {"mediaFfmpegPath": "C:/evil/ffmpeg.exe", "mediaEmbedMetadata": True},
        }
        text = export_settings_text(raw)
        self.assertNotIn("SECRET", text)
        accepted, unknown = parse_import_bundle(text)
        self.assertIn("general", accepted)
        self.assertEqual(unknown, {})

        # Unknown future section & unknown key survive round-trip parsing safely.
        accepted2, unknown2 = parse_import_bundle({
            "format": "mossdl-settings",
            "version": 99,
            "settings": {
                "general": {"futureFlag": True},
                "media": {"mediaFfmpegPath": "C:/other/ffmpeg.exe", "mediaEmbedMetadata": False},
                "futureFeature": {"flag": True},
            },
        })
        self.assertIn("futureFeature", unknown2)
        self.assertIn("general", unknown2)
        diffs = compute_settings_diff(raw, accepted2)
        by_key = {(d.section, d.key): d for d in diffs}
        self.assertFalse(by_key[("media", "mediaFfmpegPath")].default_checked)
        self.assertEqual(by_key[("media", "mediaFfmpegPath")].warning, "executable_path")
        self.assertTrue(by_key[("media", "mediaEmbedMetadata")].default_checked)

        updated = apply_selected_diff(raw, diffs, {("media", "mediaEmbedMetadata")})
        self.assertFalse(updated["media"]["mediaEmbedMetadata"])
        self.assertEqual(updated["media"]["mediaFfmpegPath"], "C:/evil/ffmpeg.exe")

    def test_portable_bundle_round_trip_and_secret_stripping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            part = t / "file.bin.part"
            journal = t / "file.bin.part.ranges.json"
            bundle = t / "file.mossdlpart"
            part.write_bytes(b"partial-bytes-12345")
            journal.write_text('{"schema":1,"size":19,"ranges":[[0,19]]}', encoding="utf-8")

            export_unfinished_bundle(
                part, journal,
                {"url": "https://example.com/file.bin", "cookies": "sid=SECRET", "headers": {"Authorization": "Bearer x"}},
                bundle,
            )
            restored = import_unfinished_bundle(bundle, t / "restored", "file.bin")
            self.assertEqual(Path(restored["part_path"]).read_bytes(), b"partial-bytes-12345")
            self.assertNotIn("cookies", restored["metadata"])
            self.assertNotIn("headers", restored["metadata"])
            self.assertEqual(restored["metadata"]["url"], "https://example.com/file.bin")


if __name__ == "__main__":
    unittest.main()

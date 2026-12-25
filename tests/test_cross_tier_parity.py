"""Cross-tier contract parity tests (engine/settings_schema.json <-> Python <-> Rust <-> TypeScript).

Prevents schema split-brain regressions like:
- general.tutorialCompleted / lastSeenTourVersion crashing Python on onboarding finish
- appearance.fontFamily failing across Rust, Python, and React
- media.* missing in Rust control-plane (wiping saved media settings)
- hostControl default drift ("shadow" vs "rust")
- Windows build_engine.ps1 diverging from scripts/build_engine.py
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from engine.service import EngineService
from engine.settings_schema import load_settings_schema, ui_setting_defaults

ROOT = Path(__file__).resolve().parents[1]


class CrossTierSettingsParityTests(unittest.TestCase):
    def test_schema_file_matches_python_defaults_and_accepts_every_key(self) -> None:
        schema = load_settings_schema()
        defaults = ui_setting_defaults()
        self.assertEqual(set(schema.keys()), set(defaults.keys()))

        # Regression assertions for the exact keys that broke v0.4.0 first-run
        self.assertIn("tutorialCompleted", defaults["general"])
        self.assertIn("lastSeenTourVersion", defaults["general"])
        self.assertEqual(defaults["general"]["hostControl"], "rust")
        self.assertIn("fontFamily", defaults["appearance"])
        self.assertEqual(defaults["appearance"]["fontFamily"], "system-ui")
        self.assertIn("media", defaults)
        self.assertGreaterEqual(len(defaults["media"]), 11)

        with tempfile.TemporaryDirectory() as tmp:
            svc = EngineService(tmp)
            try:
                svc_defaults = svc._ui_setting_defaults()
                self.assertEqual(svc_defaults, defaults)

                # Every single section/key in the canonical schema must round-trip cleanly.
                for section, fields in schema.items():
                    patch = {key: spec["default"] for key, spec in fields.items()}
                    res = svc.dispatch("ui_settings_update", {"settings": {section: patch}})
                    self.assertIn("settings", res)
                    self.assertEqual(res["settings"][section], patch)
            finally:
                svc.close()

    def test_rust_and_ts_consume_canonical_settings_schema(self) -> None:
        rust_store = (
            ROOT / "src-tauri" / "crates" / "control-plane" / "src" / "control_plane" / "store.rs"
        ).read_text(encoding="utf-8")
        ts_schema = (ROOT / "src" / "figma" / "settingsSchema.ts").read_text(encoding="utf-8")
        self.assertIn('include_str!("../../../../../engine/settings_schema.json")', rust_store)
        self.assertIn("engine/settings_schema.json", ts_schema)

    def test_windows_packager_delegates_to_unified_build_engine_py(self) -> None:
        ps1 = (ROOT / "scripts" / "build_engine.ps1").read_text(encoding="utf-8")
        py_builder = (ROOT / "scripts" / "build_engine.py").read_text(encoding="utf-8")
        self.assertIn("build_engine.py", ps1)
        self.assertNotIn("pyinstaller --clean", ps1)
        self.assertIn("settings_schema.json", py_builder)
        self.assertIn("--collect-all", py_builder)
        self.assertIn("yt_dlp_ejs", py_builder)
        self.assertIn("gallery_dl", py_builder)

    def test_tauri_capabilities_schema_key_is_valid(self) -> None:
        caps = json.loads((ROOT / "src-tauri" / "capabilities" / "default.json").read_text(encoding="utf-8"))
        self.assertIn("$schema", caps)
        self.assertNotIn("", caps)

    def test_canonical_sqlite_schema_matches_python_and_rust_embed(self) -> None:
        import sqlite3
        from engine.db import TaskStore

        schema_path = ROOT / "engine" / "schema.sql"
        schema_sql = schema_path.read_text(encoding="utf-8")
        self.assertIn("-- Indexes", schema_sql)

        rust_store = (
            ROOT / "src-tauri" / "crates" / "control-plane" / "src" / "control_plane" / "store.rs"
        ).read_text(encoding="utf-8")
        self.assertIn('include_str!("../../../../../engine/schema.sql")', rust_store)

        py_builder = (ROOT / "scripts" / "build_engine.py").read_text(encoding="utf-8")
        self.assertIn("schema.sql", py_builder)

        raw = sqlite3.connect(":memory:")
        store = TaskStore(":memory:")
        try:
            raw.executescript(schema_sql)
            raw_tables = {
                r[0]
                for r in raw.execute(
                    "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
            }
            py_tables = {
                r[0]
                for r in store.db.execute(
                    "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
            }
            self.assertEqual(raw_tables, py_tables)
            for table in sorted(py_tables):
                raw_cols = [tuple(r) for r in raw.execute(f"PRAGMA table_info({table})")]
                py_cols = [tuple(r) for r in store.db.execute(f"PRAGMA table_info({table})")]
                self.assertEqual(raw_cols, py_cols, f"column mismatch in table {table}")
            raw_indexes = {
                r[0]
                for r in raw.execute(
                    "SELECT name FROM sqlite_schema WHERE type='index' AND name NOT LIKE 'sqlite_%'"
                )
            }
            py_indexes = {
                r[0]
                for r in store.db.execute(
                    "SELECT name FROM sqlite_schema WHERE type='index' AND name NOT LIKE 'sqlite_%'"
                )
            }
            self.assertEqual(raw_indexes, py_indexes)
        finally:
            raw.close()
            store.close()


if __name__ == "__main__":
    unittest.main()

"""Tests for the pre-compiled plugin catalog index (plugins/plugins_index.json)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.plugin_catalog import (  # noqa: E402
    PLUGIN_INDEX_FILENAME,
    PLUGIN_INDEX_VERSION,
    build_plugin_index,
    load_manifest,
    load_plugin_index,
    serialize_plugin_index,
)
from engine.plugins import PluginRegistry  # noqa: E402

PLUGINS_DIR = REPO_ROOT / "plugins"
INDEX_PATH = PLUGINS_DIR / PLUGIN_INDEX_FILENAME
BUILD_SCRIPT = REPO_ROOT / "scripts" / "build_plugin_index.py"


def _write_sample_plugin(base_dir: Path, plugin_id: str, host: str, version: str = "1.0.0") -> Path:
    plugin_dir = base_dir / plugin_id
    plugin_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": 2,
        "id": plugin_id,
        "version": version,
        "display_name": plugin_id.title(),
        "category": "file-host",
        "hosts": [host],
        "match": {"schemes": ["https"], "path_regex": "/file/"},
        "capabilities": {"http": True},
        "limits": {"max_concurrent_items": 2},
        "hooks": {"resolve": "resolve"},
    }
    manifest_path = plugin_dir / "manifest.jsonc"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest_path


class TestPluginIndex(unittest.TestCase):
    def test_plugins_index_exists_and_passes_check(self) -> None:
        self.assertTrue(INDEX_PATH.is_file(), f"Missing {INDEX_PATH}")
        data = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
        self.assertEqual(data["index_version"], PLUGIN_INDEX_VERSION)
        self.assertEqual(data["plugin_count"], len(data["plugins"]))
        self.assertGreater(data["plugin_count"], 0)

        for entry in data["plugins"]:
            self.assertTrue(set(entry) >= {"dir", "manifest_relpath", "manifest", "has_icon", "has_hooks"})
            self.assertEqual(entry["manifest_relpath"], f"{entry['dir']}/manifest.jsonc")
            self.assertEqual(entry["manifest"]["id"], entry["dir"])
            self.assertIsInstance(entry["has_icon"], bool)
            self.assertIsInstance(entry["has_hooks"], bool)

        proc = subprocess.run(
            [sys.executable, str(BUILD_SCRIPT), "--check"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"--check failed:\nstdout={proc.stdout}\nstderr={proc.stderr}")

    def test_index_matches_raw_manifest_scan(self) -> None:
        raw_manifests: dict[str, dict] = {}
        raw_order: list[str] = []
        for directory in sorted(PLUGINS_DIR.iterdir()):
            if directory.is_dir() and (directory / "manifest.jsonc").is_file():
                raw_manifests[directory.name] = load_manifest(directory)
                raw_order.append(directory.name)

        for frozen_mode in (False, True):
            entries, reason = load_plugin_index(PLUGINS_DIR, frozen=frozen_mode)
            self.assertIsNone(reason)
            self.assertIsNotNone(entries)
            assert entries is not None
            indexed_order = [pid for pid, _, _ in entries]
            self.assertEqual(indexed_order, raw_order)
            for pid, pdir, manifest in entries:
                self.assertEqual(pdir, PLUGINS_DIR / pid)
                self.assertEqual(manifest, raw_manifests[pid])
                self.assertEqual(manifest["hosts"], raw_manifests[pid]["hosts"])
                self.assertEqual(manifest["match"], raw_manifests[pid]["match"])

    def test_registry_loads_identical_state_from_index_and_raw_scan(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            _write_sample_plugin(tmp_path, "alpha", "alpha.example")
            _write_sample_plugin(tmp_path, "beta", "beta.example")

            raw_entries, raw_reason = load_plugin_index(tmp_path, frozen=False)
            self.assertIsNone(raw_entries)
            self.assertEqual(raw_reason, "index_missing")

            reg_raw = PluginRegistry(external_dirs=[tmp_path])

            index_data = build_plugin_index(tmp_path)
            (tmp_path / PLUGIN_INDEX_FILENAME).write_text(serialize_plugin_index(index_data), encoding="utf-8")

            idx_entries, idx_reason = load_plugin_index(tmp_path, frozen=False)
            self.assertIsNone(idx_reason)
            self.assertIsNotNone(idx_entries)

            reg_indexed = PluginRegistry(external_dirs=[tmp_path])

            self.assertEqual(reg_indexed.order, reg_raw.order)
            self.assertEqual(reg_indexed.manifests, reg_raw.manifests)
            self.assertEqual(reg_indexed.provider_catalog(), reg_raw.provider_catalog())
            self.assertEqual(reg_indexed.provider_for("https://alpha.example/file/123"), "alpha")
            self.assertEqual(reg_indexed.provider_for("https://beta.example/file/456"), "beta")

    def test_stale_index_falls_back_to_manifest_scan(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            manifest_path = _write_sample_plugin(tmp_path, "freshplug", "old.example", version="1.0.0")
            index_path = tmp_path / PLUGIN_INDEX_FILENAME
            index_path.write_text(serialize_plugin_index(build_plugin_index(tmp_path)), encoding="utf-8")

            _write_sample_plugin(tmp_path, "freshplug", "new.example", version="2.0.0")
            index_mtime = index_path.stat().st_mtime
            os.utime(manifest_path, (index_mtime + 10.0, index_mtime + 10.0))

            entries, reason = load_plugin_index(tmp_path, frozen=False)
            self.assertIsNone(entries)
            self.assertIsNotNone(reason)
            assert reason is not None
            self.assertTrue(reason.startswith("index_stale_mtime"))

            with self.assertLogs("engine.plugins", level="DEBUG") as cm:
                reg = PluginRegistry(external_dirs=[tmp_path])

            self.assertEqual(reg.manifests["freshplug"]["version"], "2.0.0")
            self.assertEqual(reg.manifests["freshplug"]["hosts"], ["new.example"])
            self.assertTrue(any("falling back to manifest.jsonc scan" in msg for msg in cm.output))

    def test_frozen_mode_loads_index_directly_without_manifest_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            manifest_path = _write_sample_plugin(tmp_path, "frozenplug", "frozen.example")
            index_path = tmp_path / PLUGIN_INDEX_FILENAME
            index_path.write_text(serialize_plugin_index(build_plugin_index(tmp_path)), encoding="utf-8")
            manifest_path.unlink()

            entries, reason = load_plugin_index(tmp_path, frozen=True)
            self.assertIsNone(reason)
            self.assertIsNotNone(entries)
            assert entries is not None
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0][0], "frozenplug")
            self.assertEqual(entries[0][2]["hosts"], ["frozen.example"])

    def test_build_script_check_fails_when_missing_or_stale(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp_path = Path(td)
            _write_sample_plugin(tmp_path, "checkplug", "check.example")

            missing = subprocess.run(
                [sys.executable, str(BUILD_SCRIPT), "--plugins-dir", str(tmp_path), "--check"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(missing.returncode, 0)

            built = subprocess.run(
                [sys.executable, str(BUILD_SCRIPT), "--plugins-dir", str(tmp_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(built.returncode, 0)

            ok = subprocess.run(
                [sys.executable, str(BUILD_SCRIPT), "--plugins-dir", str(tmp_path), "--check"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(ok.returncode, 0)

            _write_sample_plugin(tmp_path, "checkplug", "changed.example", version="1.0.1")
            stale = subprocess.run(
                [sys.executable, str(BUILD_SCRIPT), "--plugins-dir", str(tmp_path), "--check"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(stale.returncode, 0)


if __name__ == "__main__":
    unittest.main()

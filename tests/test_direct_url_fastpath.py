from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine.plugins import PluginRegistry

PLUGINS_INDEX = REPO_ROOT / "plugins" / "plugins_index.json"
CONTROL_PLANE = REPO_ROOT / "src-tauri" / "crates" / "control-plane" / "src" / "control_plane"
PLUGIN_MATCHER_RS = CONTROL_PLANE / "plugin_matcher.rs"
DIRECT_URL_RS = CONTROL_PLANE / "direct_url.rs"
DIRECT_META_RS = CONTROL_PLANE / "direct_meta.rs"


class TestDirectUrlFastpath(unittest.TestCase):
    def test_plugins_index_schema_compatible_with_rust_matcher(self) -> None:
        self.assertTrue(PLUGINS_INDEX.is_file(), f"missing {PLUGINS_INDEX}")
        data = json.loads(PLUGINS_INDEX.read_text(encoding="utf-8"))
        self.assertIsInstance(data.get("plugins"), list)
        self.assertGreaterEqual(len(data["plugins"]), 70)

        supported_nontrivial_regexes = {
            "^/d/",
            "^/t/",
            "^/.+",
            "^/(file|folder)/",
            "^/[0-9a-fA-F]{32}(?:/|$)",
            "^/[0-9a-z]{12}(?:/|$)",
            "^/(?:download/free/)?[0-9a-z]{12}(?:/|\\.|$)",
            "^/[A-Za-z0-9]{4,40}/file(?:/|$)",
            "^/(?:d/|t/|[^/]+)",
            "^/(mod|plugin|datapack|shader|resourcepack|modpack|project)/[^/]+",
            "^/(?:projects/[^/]+/files/.+/download/?|project/[^/]+/.+)$",
        }
        for entry in data["plugins"]:
            self.assertIsInstance(entry.get("dir"), str)
            self.assertTrue(entry["dir"])
            manifest = entry.get("manifest")
            self.assertIsInstance(manifest, dict)
            self.assertIsInstance(manifest.get("id"), str)
            self.assertTrue(manifest["id"])
            self.assertIsInstance(manifest.get("hosts", []), list)
            match_cfg = manifest.get("match", {})
            self.assertIsInstance(match_cfg, dict)
            self.assertIsInstance(match_cfg.get("schemes", []), list)
            path_regex = match_cfg.get("path_regex")
            if path_regex not in (None, "", ".*"):
                ok = path_regex in supported_nontrivial_regexes or (
                    path_regex.startswith("^") and not any(ch in path_regex[1:] for ch in "()[]*+?|\\")
                )
                self.assertTrue(ok, f"unhandled path_regex {path_regex!r} in plugin {manifest['id']}")

    def test_python_registry_parity_for_fastpath_routing(self) -> None:
        registry = PluginRegistry()
        specialized_cases = {
            "https://www.mediafire.com/file/abc123/test.zip/file": "mediafire",
            "https://mega.nz/file/AbCdEf#key123": "mega",
            "https://gofile.io/d/XyZ789": "gofile",
            "https://pixeldrain.com/u/abcd1234": "pixeldrain",
            "https://huggingface.co/org/repo/resolve/main/model.bin": "huggingface",
            "https://tenant.sharepoint.com/sites/team/file.zip": "onedrive",
        }
        for url, expected in specialized_cases.items():
            self.assertEqual(registry.provider_for(url), expected, f"parity mismatch for {url}")

        direct_cases = [
            "https://cdn.example.org/releases/app-v1.0.zip",
            "https://mega.nz/about",
        ]
        for url in direct_cases:
            self.assertEqual(registry.provider_for(url), "generic", f"expected generic for {url}")

    def test_rust_module_line_budgets(self) -> None:
        matcher_lines = PLUGIN_MATCHER_RS.read_text(encoding="utf-8").splitlines()
        direct_lines = DIRECT_URL_RS.read_text(encoding="utf-8").splitlines()
        self.assertLess(len(matcher_lines), 320)
        self.assertLess(len(direct_lines), 280)

    def test_gate3_public_symbols_present(self) -> None:
        matcher_src = PLUGIN_MATCHER_RS.read_text(encoding="utf-8")
        for symbol in (
            "pub enum UrlMatchOutcome",
            "MatchedPlugin",
            "GenericDirectCandidate",
            "UnsupportedScheme",
            "pub struct PluginIndexMatcher",
            "pub fn from_index_file",
            "pub fn from_json_str",
            "pub fn match_url",
        ):
            self.assertIn(symbol, matcher_src)

        direct_src = DIRECT_URL_RS.read_text(encoding="utf-8")
        self.assertIn('include!("direct_meta.rs")', direct_src)
        direct_src += DIRECT_META_RS.read_text(encoding="utf-8")
        for symbol in (
            "pub struct DirectProbeMeta",
            "pub enum DirectFastPathDecision",
            "pub async fn probe_direct_url",
            "pub fn build_transfer_core_download_params",
            "[DIRECT_FASTPATH_ESCALATE_PYTHON]",
            "known_size",
            "known_accept_ranges",
        ):
            self.assertIn(symbol, direct_src)


if __name__ == "__main__":
    unittest.main()

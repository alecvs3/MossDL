"""Contract & manifest alignment tests for the Rust JSON recipe runner (`recipe.rs`)."""
from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.plugin_catalog import loads_jsonc
from plugins.huggingface.provider import _build_direct_url, parse_hf_url

RECIPE_RS = ROOT / "src-tauri" / "crates" / "control-plane" / "src" / "control_plane" / "recipe.rs"
PLUGINS_DIR = ROOT / "plugins"

EXPECTED_RECIPES = {
    "pixeldrain": {
        "required_hosts": ["pixeldrain.com"],
        "api_url": "https://pixeldrain.com/api/file/{id}/info",
        "direct_url": "https://pixeldrain.com/api/file/{id}?download",
    },
    "catbox": {
        "required_hosts": ["files.catbox.moe"],
        "api_url": None,
        "direct_url": "{source_url}",
    },
    "huggingface": {
        "required_hosts": ["huggingface.co", "hf.co"],
        "api_url": None,
        "direct_url": "https://huggingface.co/{org}/{repo}/resolve/{rev}/{path}?download=true",
    },
}


class TestRustRecipeRunner(unittest.TestCase):
    def _recipe_source(self) -> str:
        self.assertTrue(RECIPE_RS.is_file(), f"Missing Rust recipe runner: {RECIPE_RS}")
        return RECIPE_RS.read_text(encoding="utf-8")

    def test_recipe_module_line_budget_and_lightweight_deps(self) -> None:
        src = self._recipe_source()
        self.assertLess(len(src.splitlines()), 290)
        self.assertNotIn("use regex::", src)
        self.assertNotIn("regex::Regex", src)

    def test_gate3_public_api_symbols(self) -> None:
        src = self._recipe_source()
        required_symbols = [
            'pub const FALLBACK_PREFIX: &str = "[RUST_RECIPE_FALLBACK_PYTHON]";',
            "pub struct ResolvedRecipeItem",
            "pub provider: String",
            "pub source_url: String",
            "pub direct_url: String",
            "pub filename: String",
            "pub size: Option<u64>",
            "pub accept_ranges: bool",
            "pub headers: HashMap<String, String>",
            "pub enum RecipeOutcome",
            "Resolved(Vec<ResolvedRecipeItem>)",
            "FallbackToPython { provider: String, reason: String }",
            "pub struct RustRecipe",
            "pub fn builtin_recipes() -> Vec<RustRecipe>",
            "pub async fn execute_recipe(",
            "pub async fn try_resolve_recipe(",
        ]
        for sym in required_symbols:
            self.assertIn(sym, src)

    def test_builtin_recipes_align_with_real_plugin_manifests(self) -> None:
        src = self._recipe_source()
        for provider_id in sorted(EXPECTED_RECIPES):
            with self.subTest(provider_id=provider_id):
                manifest_path = PLUGINS_DIR / provider_id / "manifest.jsonc"
                self.assertTrue(manifest_path.is_file(), f"Missing plugin manifest: {manifest_path}")
                manifest = loads_jsonc(manifest_path.read_text(encoding="utf-8"))

                self.assertEqual(manifest["id"], provider_id)
                manifest_hosts = {h.lower() for h in manifest.get("hosts", [])}
                manifest_schemes = {s.lower() for s in manifest.get("match", {}).get("schemes", [])}
                self.assertIn("https", manifest_schemes)

                spec = EXPECTED_RECIPES[provider_id]
                self.assertIn(f'provider_id: "{provider_id}"', src)
                for host in spec["required_hosts"]:
                    self.assertIn(host, manifest_hosts)
                    self.assertIn(f'"{host}"', src)
                self.assertIn(f'"{spec["direct_url"]}"', src)
                if spec["api_url"]:
                    self.assertIn(f'"{spec["api_url"]}"', src)

    def test_huggingface_blob_rewrite_matches_python_provider(self) -> None:
        blob_url = "https://huggingface.co/org/repo/blob/main/dir/model.safetensors"
        info = parse_hf_url(blob_url)
        self.assertTrue(info.is_file)
        expected_direct = _build_direct_url(info, info.subpath)
        self.assertEqual(expected_direct, "https://huggingface.co/org/repo/resolve/main/dir/model.safetensors?download=true")

        tree_info = parse_hf_url("https://huggingface.co/org/repo/tree/main")
        self.assertFalse(tree_info.is_file)

    def test_fallback_telemetry_rules_and_unit_tests_present(self) -> None:
        src = self._recipe_source()
        for marker in (
            "non-2xx status",
            "json parse",
            "missing required json field",
            "no built-in rust recipe",
            "/l/album1",
            "403 Forbidden",
            "500 Internal Server Error",
            "/tree/main",
        ):
            self.assertIn(marker, src)
        self.assertIsNotNone(re.search(r"#\[tokio::test\]", src))


if __name__ == "__main__":
    unittest.main()

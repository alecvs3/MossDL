from __future__ import annotations

import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


class TestLinuxWindowConfig(unittest.TestCase):
    def test_base_tauri_config_is_opaque_and_windows_override_enables_mica(self) -> None:
        base = json.loads((ROOT / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
        win = json.loads((ROOT / "src-tauri" / "tauri.windows.conf.json").read_text(encoding="utf-8"))

        base_main = base["app"]["windows"][0]
        win_main = win["app"]["windows"][0]

        self.assertEqual(base_main["label"], "main")
        self.assertFalse(base_main.get("transparent", False))
        self.assertNotIn("windowEffects", base_main)

        self.assertEqual(win_main["label"], "main")
        self.assertTrue(win_main.get("transparent"))
        self.assertEqual(win_main.get("windowEffects", {}).get("effects"), ["mica"])
        for shared_key in ("title", "decorations", "resizable", "visible", "focus", "width", "height", "minWidth", "minHeight"):
            self.assertEqual(base_main[shared_key], win_main[shared_key], f"Window key mismatch for {shared_key}")

    def test_linux_css_disables_backdrop_filter(self) -> None:
        css = (ROOT / "src" / "figma" / "index.css").read_text(encoding="utf-8")
        self.assertIn("html.platform-linux", css)
        self.assertIn("backdrop-filter: none !important;", css)


if __name__ == "__main__":
    unittest.main()

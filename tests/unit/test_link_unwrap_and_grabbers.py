"""Unit tests for link unwrapping, .ef2 import, and GitHub/Hugging Face grabbers."""
from __future__ import annotations

import base64
import unittest

from engine.grabbers import (
    assets_from_github_release_json,
    assets_from_huggingface_tree_json,
    parse_github_release_url,
    parse_huggingface_url,
)
from engine.link_unwrap import (
    extract_links_from_text,
    parse_ef2_blocks,
    parse_shortcut_file_text,
    sanitize_imported_filename,
    unwrap_link,
)


class LinkUnwrapAndGrabbersTests(unittest.TestCase):
    def test_unwraps_thunder_flashget_and_qqdl_and_blocks_bad_schemes(self) -> None:
        target = "https://example.com/archive.zip"
        thunder = "thunder://" + base64.b64encode(f"AA{target}ZZ".encode()).decode()
        flashget = "flashget://" + base64.b64encode(f"[FLASHGET]{target}[FLASHGET]".encode()).decode() + "&123"
        qqdl = "qqdl://" + base64.b64encode(target.encode()).decode()
        self.assertEqual(unwrap_link(thunder), target)
        self.assertEqual(unwrap_link(flashget), target)
        self.assertEqual(unwrap_link(qqdl), target)

        evil = "thunder://" + base64.b64encode(b"AAjavascript:alert(1)ZZ").decode()
        self.assertIsNone(unwrap_link(evil))

    def test_shortcut_ef2_and_text_extraction(self) -> None:
        self.assertEqual(
            parse_shortcut_file_text("[InternetShortcut]\nURL=https://a.example/f.iso\n"),
            "https://a.example/f.iso",
        )
        self.assertEqual(sanitize_imported_filename(r"C:\evil\CON.txt"), "CON_.txt")
        blocks = parse_ef2_blocks("<\nhttps://a.example/123.bin\nfilename: ../01 - Ep.mp4\n>")
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0].filename, "01 - Ep.mp4")

        found = extract_links_from_text(
            "grab https://a.example/x.zip and https://b.example/y.zip",
            existing_urls=["https://a.example/x.zip"],
        )
        self.assertEqual(found, ["https://b.example/y.zip"])

    def test_github_and_huggingface_grabbers_pin_and_filter_traversal(self) -> None:
        self.assertEqual(
            parse_github_release_url("https://github.com/org/repo/releases/tag/v1.0.0"),
            ("org", "repo", "v1.0.0"),
        )
        assets, skipped = assets_from_github_release_json({
            "assets": [
                {"name": "app.exe", "browser_download_url": "https://github.com/a/b/c", "size": 42, "digest": "sha256:" + "a" * 64},
                {"name": "../evil.exe", "browser_download_url": "https://github.com/a/b/d", "size": 10},
            ]
        })
        self.assertEqual(len(assets), 1)
        self.assertEqual(skipped, 1)
        self.assertEqual(assets[0].sha256, "a" * 64)

        self.assertEqual(
            parse_huggingface_url("https://huggingface.co/datasets/org/ds/tree/main/sub"),
            ("datasets", "org", "ds", "main", "sub"),
        )
        hf_assets, hf_skip = assets_from_huggingface_tree_json("models", "org", "m", "deadbeef", [
            {"type": "file", "path": "onnx/model.onnx", "size": 100, "lfs": {"oid": "b" * 64, "size": 999}},
            {"type": "file", "path": "../escape.bin", "size": 5},
        ])
        self.assertEqual(len(hf_assets), 1)
        self.assertEqual(hf_skip, 1)
        self.assertEqual(hf_assets[0].size, 999)
        self.assertIn("/resolve/deadbeef/onnx/model.onnx", hf_assets[0].url)


if __name__ == "__main__":
    unittest.main()

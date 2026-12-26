"""Unit & parity tests for Explore V6.3: manifest isolation, 3-state supervision, F6+S1/S2, and ISAB."""
from __future__ import annotations

import importlib.util
import json
import math
import tempfile
import unittest
from pathlib import Path

from engine.explore_features_v2 import V2_FEATURE_NAMES, extract_v2_features

# Training tools, not in requirements.txt: CI skips this file, a training machine runs it.
MISSING = [name for name in ("numpy", "torch") if importlib.util.find_spec(name) is None]
if not MISSING:
    import numpy as np
    import torch

    from benchmark.explore_corpus.v6_isab import ISABSetRanker, export_isab_to_rust_json
    from benchmark.explore_corpus.v6_manifest import (
        MANIFEST_PATH,
        compute_3state_supervision,
        etld_plus_one,
        partition_entity,
        verify_manifest,
    )


def setUpModule() -> None:
    if MISSING:
        raise unittest.SkipTest(f"needs the Explore training packages: {', '.join(MISSING)}")


class TestV63ManifestAndSupervision(unittest.TestCase):
    def test_etld_plus_one_and_github_partitioning(self) -> None:
        self.assertEqual(etld_plus_one("https://www.bbc.co.uk/downloads"), "bbc.co.uk")
        self.assertEqual(etld_plus_one("https://sub.example.com.au/file"), "example.com.au")
        self.assertEqual(etld_plus_one("https://user.github.io/app/"), "user.github.io")
        self.assertEqual(partition_entity("https://github.com/ownerA/repo1/releases"), "github.com/ownera")
        self.assertEqual(partition_entity("https://github.com/ownerB/repo2/releases"), "github.com/ownerb")
        self.assertNotEqual(
            partition_entity("https://github.com/ownerA/repo1"),
            partition_entity("https://github.com/ownerB/repo2"),
        )

    def test_3state_supervision_masks_unexplored_sibling_episodes(self) -> None:
        cands = [
            {"text": "Show.S01E01.1080p.mkv", "href_host": "host.example", "dom_region": "article"},
            {"text": "Show.S01E02.1080p.mkv", "href_host": "host.example", "dom_region": "article"},
            {"text": "Show.S01E03.1080p.mkv", "href_host": "host.example", "dom_region": "article"},
            {"text": "Free VPN Ad", "href_host": "ads.example", "dom_region": "aside"},
            {"text": "Privacy Policy", "href_host": "site.example", "dom_region": "footer"},
        ]
        state, sib_mask = compute_3state_supervision(cands, positive_indices=[0], decoy_indices=[3])
        self.assertEqual(state.tolist(), [1, -1, -1, 0, -1])
        # Unexplored sibling episodes 2 & 3 must be masked out of negative loss; footer link is not a sibling
        self.assertEqual(sib_mask.tolist(), [False, True, True, False, False])

    def test_frozen_manifest_verifies_zero_leaks(self) -> None:
        if not MANIFEST_PATH.is_file():
            self.skipTest("v6_manifest.json not present locally")
        m = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        summary = verify_manifest(m)
        self.assertEqual(summary["trajectory_leaks"], 0)
        self.assertEqual(summary["entity_leaks"], 0)
        self.assertEqual(summary["external_train_leaks"], 0)


class TestV63FeaturesF6AndS1S2(unittest.TestCase):
    def test_feature_count_and_context_aware_f6(self) -> None:
        self.assertEqual(len(V2_FEATURE_NAMES), 32)
        cands = [
            {"url": "https://dl.example.org/app-2.10-win64.exe", "text": "App v2.10 Windows x64", "filename_hint": "app-2.10-win64.exe", "host": "dl.example.org", "dom_region": "main", "section_heading": "Downloads"},
            {"url": "https://dl.example.org/app-2.9-win64.exe", "text": "App v2.9 Windows x64", "filename_hint": "app-2.9-win64.exe", "host": "dl.example.org", "dom_region": "main", "section_heading": "Downloads"},
            {"url": "https://dl.example.org/app-2.10-linux.AppImage", "text": "App v2.10 Linux", "filename_hint": "app-2.10-linux.AppImage", "host": "dl.example.org", "dom_region": "main", "section_heading": "Downloads"},
            {"url": "https://dl.example.org/app-2.10-src.zip", "text": "Source code (zip)", "filename_hint": "app-2.10-src.zip", "host": "dl.example.org", "dom_region": "main", "section_heading": "Downloads"},
            {"url": "https://dl.example.org/vc_redist.x64.exe", "text": "vc_redist.x64.exe", "filename_hint": "vc_redist.x64.exe", "host": "dl.example.org", "dom_region": "main", "section_heading": "Downloads"},
        ]
        vecs = extract_v2_features(cands, page_title="App Download", source_url="https://dl.example.org/app", target_os="windows")
        self.assertEqual(len(vecs[0]), 32)
        self.assertEqual(vecs[0][18], 1.0)  # matches_intended_os
        self.assertEqual(vecs[0][19], 0.0)  # wrong_os_with_alt
        self.assertEqual(vecs[0][23], 1.0)  # v2.10 newest
        self.assertEqual(vecs[1][23], 0.0)  # v2.9 older
        self.assertEqual(vecs[2][19], 1.0)  # linux wrong_os on Windows
        self.assertEqual(vecs[3][20], 1.0)  # is_source_pkg_unexpected
        self.assertEqual(vecs[4][21], 1.0)  # is_prereq_runtime_unexpected
        self.assertEqual(vecs[0][26], 1.0)  # positive heading intent

        # Intent hierarchy: Windows user on Linux-specific page -> Linux is intended, NOT wrong!
        lin = extract_v2_features(cands, page_title="App for Linux Download", source_url="https://dl.example.org/linux", target_os="windows")
        self.assertEqual(lin[2][18], 1.0)
        self.assertEqual(lin[2][19], 0.0)

    def test_identical_buttons_recover_sequence_from_section_headings(self) -> None:
        # Track #9 paired regression: identical buttons on an unknown host with sequential headings
        # (both English and non-English) must recover slot_entropy_norm and sequence_completeness.
        for label, heading_fmt in (("en", "Episode {}"), ("jp", "第{}話")):
            with self.subTest(label):
                cards = [
                    {
                        "url": f"https://unknown-locker.example/drive/id{i}",
                        "text": "HSA 1",
                        "filename_hint": "",
                        "host": "unknown-locker.example",
                        "dom_region": "",
                        "section_heading": heading_fmt.format(i),
                    }
                    for i in range(1, 7)
                ]
                vecs = extract_v2_features(cards, page_title="Series S3", source_url="https://index.example/s3")
                self.assertGreater(vecs[0][12], 0.4)   # slot_entropy_norm
                self.assertAlmostEqual(vecs[0][13], 1.0, places=5)  # sequence_completeness

        # Opposite guardrail: identical nav buttons pointing to the same URL must NOT trigger a sequence.
        nav = [
            {
                "url": "https://index.example/",
                "text": "HSA 1",
                "host": "index.example",
                "dom_region": "nav",
                "section_heading": f"Section {i}",
            }
            for i in range(1, 5)
        ]
        nav_vecs = extract_v2_features(nav, page_title="Series S3", source_url="https://index.example/s3")
        self.assertEqual(nav_vecs[0][12], 0.0)
        self.assertEqual(nav_vecs[0][13], 0.0)

        # Opposite guardrail: non-chrome identical buttons repeating the exact same URL must NOT trigger.
        dup = [
            {
                "url": "https://unknown-locker.example/drive/same",
                "text": "HSA 1",
                "host": "unknown-locker.example",
                "dom_region": "",
                "section_heading": f"Episode {i}",
            }
            for i in range(1, 5)
        ]
        dup_vecs = extract_v2_features(dup, page_title="Series S3", source_url="https://index.example/s3")
        self.assertEqual(dup_vecs[0][13], 0.0)


class TestV63ISABRanker(unittest.TestCase):
    def test_isab_padded_batch_matches_single_and_exports_v2_json(self) -> None:
        torch.manual_seed(7)
        net = ISABSetRanker(in_dim=64, d_model=48, n_heads=4, m_inducing=16, dropout=0.0).eval()
        x1 = torch.randn(10, 64)
        x2 = torch.randn(6, 64)
        with torch.inference_mode():
            r1, ro1, c1 = net(x1)
            r2, ro2, c2 = net(x2)

            x_pad = torch.zeros(2, 10, 64)
            x_pad[0, :10] = x1
            x_pad[1, :6] = x2
            mask = torch.ones(2, 10, dtype=torch.bool)
            mask[0, :10] = False
            mask[1, :6] = False
            rb, rob, cb = net(x_pad, key_padding_mask=mask)

        self.assertLess(float((r1 - rb[0, :10]).abs().max()), 1e-4)
        self.assertLess(float((r2 - rb[1, :6]).abs().max()), 1e-4)
        self.assertLess(float((ro2 - rob[1, :6]).abs().max()), 1e-4)
        self.assertLess(float((c2 - cb[1, :6]).abs().max()), 1e-4)

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "isab.json"
            payload = export_isab_to_rust_json(net, np.zeros(64, dtype=np.float32), np.ones(64, dtype=np.float32), [f"f{i}" for i in range(64)], out)
            self.assertEqual(payload["version"], 2)
            self.assertEqual(payload["arch"], "isab")
            self.assertEqual(payload["m_inducing"], 16)
            self.assertIn("blocks.0.inducing_points", payload["weights"])
            self.assertIn("blocks.1.mab2.q_proj.weight", payload["weights"])


if __name__ == "__main__":
    unittest.main()

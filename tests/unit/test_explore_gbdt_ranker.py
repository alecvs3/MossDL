"""Unit and Rust/Python parity tests for Phase 3 Explore GBDT ranker."""
from __future__ import annotations

import json
import subprocess
import unittest
from dataclasses import asdict
from pathlib import Path

from engine.explore_features import (
    FEATURE_COUNT,
    FEATURE_NAMES,
    ExploreFeatureCandidate,
    ExploreFeaturePageContext,
    extract_page_features,
)
from engine.explore_gbdt import DEFAULT_MODEL_PATH, GbdtModel, default_model

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def _find_transfer_core_bin() -> Path | None:
    for rel in (
        "src-tauri/target/debug/transfer-core.exe",
        "src-tauri/target/release/transfer-core.exe",
        "src-tauri/target/debug/transfer-core",
        "src-tauri/target/release/transfer-core",
    ):
        p = REPO_ROOT / rel
        if p.is_file():
            return p
    return None


def _call_rust_gbdt(
    bin_path: Path,
    candidates: list[ExploreFeatureCandidate],
    ctx: ExploreFeaturePageContext,
    explain_k: int = 3,
) -> dict:
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "explore_gbdt_score",
        "params": {
            "context": asdict(ctx),
            "candidates": [asdict(c) for c in candidates],
            "explain_k": explain_k,
        },
    }
    proc = subprocess.run(
        [str(bin_path)],
        input=(json.dumps(payload) + "\n").encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=15,
        check=True,
    )
    for line in proc.stdout.decode("utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        if msg.get("id") == 1:
            if msg.get("error"):
                raise AssertionError(f"Rust RPC error: {msg['error']}")
            return msg["result"]
    raise AssertionError("No JSON-RPC response from transfer-core")


class RankPercentileTests(unittest.TestCase):
    def test_strict_order_and_near_ties(self):
        for values in ([1.0], [0.0] * 100, [0, 0, 1e-12, 1.1e-12, 2, 2, 99, 99 + 1e-12]):
            rows = extract_page_features([{"base_score": score} for score in values])
            for score, row in zip(values, rows):
                lower = sum(v < score for v in values)
                ties = sum(abs(v - score) <= 1e-12 for v in values)
                expected = 1.0 if len(values) == 1 else (lower + (ties - 1) / 2) / (len(values) - 1)
                self.assertEqual(row[2], expected)


class TestExploreGbdtRanker(unittest.TestCase):
    def test_schema_36_features_matches_model_json(self) -> None:
        self.assertEqual(FEATURE_COUNT, 36)
        self.assertEqual(len(set(FEATURE_NAMES)), 36)
        model = default_model()
        self.assertEqual(model.feature_names, FEATURE_NAMES)
        raw = json.loads(DEFAULT_MODEL_PATH.read_text(encoding="utf-8"))
        self.assertEqual(raw["version"], 1)
        self.assertEqual(tuple(raw["feature_names"]), FEATURE_NAMES)
        self.assertGreaterEqual(len(model.trees), 8)

    def test_page_relative_dynamic_zscore_shifts_candidate_score(self) -> None:
        model = default_model()
        target = ExploreFeatureCandidate(
            id="target",
            url="https://example.org/files/app-setup.zip",
            text="Download App Setup",
            dom_region="main",
            base_score=55.0,
        )
        weak_peers = [
            ExploreFeatureCandidate(id=f"w{i}", url=f"https://example.org/p{i}.html", text="Link", base_score=15.0)
            for i in range(4)
        ]
        strong_peers = [
            ExploreFeatureCandidate(id=f"s{i}", url=f"https://example.org/f{i}.rar", text="Download", base_score=95.0, is_known_hoster=True)
            for i in range(4)
        ]
        ctx = ExploreFeaturePageContext(page_title="App Setup", source_url="https://example.org/")

        f_weak = extract_page_features([target, *weak_peers], ctx)[0]
        f_strong = extract_page_features([target, *strong_peers], ctx)[0]

        z_idx = FEATURE_NAMES.index("base_score_zscore")
        rank_idx = FEATURE_NAMES.index("base_score_rank_pct")
        gap_idx = FEATURE_NAMES.index("base_score_gap_to_top")

        self.assertGreater(f_weak[z_idx], 1.5)
        self.assertLess(f_strong[z_idx], -1.5)
        self.assertEqual(f_weak[rank_idx], 1.0)
        self.assertEqual(f_strong[rank_idx], 0.0)
        self.assertEqual(f_weak[gap_idx], 0.0)
        self.assertAlmostEqual(f_strong[gap_idx], 0.40, places=9)
        self.assertGreater(model.predict_raw(f_weak), model.predict_raw(f_strong))

    def test_media_suppressed_when_page_has_real_downloads(self) -> None:
        model = default_model()
        img = ExploreFeatureCandidate(
            id="img",
            url="https://cdn.example.org/cover.jpg",
            text="Cover",
            dom_region="main",
            base_score=60.0,
            is_image=True,
            file_kind="pictures",
        )
        archive = ExploreFeatureCandidate(
            id="arc",
            url="https://fuckingfast.co/x#Game.part01.rar",
            text="Download Game",
            dom_region="main",
            base_score=90.0,
            is_known_hoster=True,
        )
        ctx = ExploreFeaturePageContext(page_title="Game", source_url="https://example.org/")
        f_gallery = extract_page_features([img], ctx)[0]
        f_with_dl = extract_page_features([img, archive], ctx)[0]
        self.assertEqual(f_gallery[FEATURE_NAMES.index("page_has_real_downloads")], 0.0)
        self.assertEqual(f_with_dl[FEATURE_NAMES.index("page_has_real_downloads")], 1.0)
        self.assertGreater(model.predict_score_0_100(f_gallery), model.predict_score_0_100(f_with_dl))

    def test_temporal_and_explainability(self) -> None:
        model = default_model()
        base = ExploreFeatureCandidate(
            id="btn",
            url="https://host.example/step2",
            text="Continue to Download",
            tag="button",
            dom_region="main",
            element_classes=["btn-primary"],
            base_score=65.0,
            bbox_top=300.0,
        )
        temporal = ExploreFeatureCandidate(
            **{**asdict(base), "newly_appeared": True, "became_enabled": True, "href_mutated": True, "hop_index": 2}
        )
        ctx = ExploreFeaturePageContext(page_title="Release", source_url="https://host.example/step1")
        f_base = extract_page_features([base], ctx)[0]
        f_temp = extract_page_features([temporal], ctx)[0]
        self.assertGreater(model.predict_raw(f_temp), model.predict_raw(f_base))
        top3 = model.explain_top_features(f_temp, k=3)
        self.assertEqual(len(top3), 3)
        self.assertGreaterEqual(abs(top3[0][1]), abs(top3[1][1]))
        self.assertGreaterEqual(abs(top3[1][1]), abs(top3[2][1]))

    def test_rust_python_exact_parity(self) -> None:
        bin_path = _find_transfer_core_bin()
        if bin_path is None:
            self.skipTest("transfer-core binary not built yet")

        candidates = [
            ExploreFeatureCandidate(
                id="main_rar",
                url="https://fuckingfast.co/dl/1?token=abc123#Cyberpunk_2077_v2.5.part01.rar",
                text="Download Cyberpunk 2077 v2.5 (45.2 GB)",
                dom_region="main",
                element_classes=["btn", "btn-download"],
                spoiler_depth=1,
                base_score=94.0,
                bbox_width=240.0,
                bbox_height=48.0,
                bbox_top=310.0,
                is_known_hoster=True,
                newly_appeared=True,
                hop_index=1,
            ),
            ExploreFeatureCandidate(
                id="step_form",
                url="https://mirror.example.org/get.php?id=99",
                text="Continue — Télécharger free download",
                tag="form",
                method="POST",
                dom_region="article",
                element_classes=["cta-submit"],
                base_score=68.0,
                bbox_width=180.0,
                bbox_height=40.0,
                bbox_top=620.0,
                became_enabled=True,
                href_mutated=True,
                hop_index=2,
            ),
            ExploreFeatureCandidate(
                id="exe_direct",
                url="https://releases.example.org/app-3.1.0-setup.exe?X-Amz-Signature=deadbeef",
                text="App Installer 3.1.0",
                dom_region="main",
                base_score=85.0,
                size_bytes=125_000_000,
                bbox_width=160.0,
                bbox_height=36.0,
                bbox_top=None,
            ),
            ExploreFeatureCandidate(
                id="chrome_ad",
                url="https://ads.doubleclick.net/click?ad=1",
                text="Upgrade to Premium High-Speed Download",
                dom_region="aside",
                base_score=10.0,
                is_ad=True,
                is_disabled=True,
                bbox_width=300.0,
                bbox_height=250.0,
                bbox_top=1200.0,
            ),
            ExploreFeatureCandidate(
                id="checksum",
                url="https://releases.example.org/app-3.1.0-setup.exe.sha256",
                text="SHA256 Checksum",
                file_kind="checksums",
                dom_region="main",
                base_score=20.0,
                is_visible=False,
            ),
            ExploreFeatureCandidate(
                id="shortlink",
                url="https://ouo.io/xyz999",
                text="Skip Ad & Get Link",
                dom_region="section",
                base_score=68.0,
                is_shortlink=True,
                above_fold=True,
            ),
        ]
        ctx = ExploreFeaturePageContext(
            page_title="Cyberpunk 2077 Ultimate Edition v2.5",
            source_url="https://example.org/cyberpunk-2077/",
            viewport_height=900.0,
        )

        rust_resp = _call_rust_gbdt(bin_path, candidates, ctx, explain_k=3)
        self.assertEqual(tuple(rust_resp["feature_names"]), FEATURE_NAMES)

        py_feats = extract_page_features(candidates, ctx)
        model = default_model()
        self.assertEqual(len(rust_resp["results"]), len(candidates))

        for idx, (cand, fv, rs) in enumerate(zip(candidates, py_feats, rust_resp["results"])):
            self.assertEqual(rs["id"], cand.id)
            self.assertEqual(len(rs["features"]), FEATURE_COUNT)
            for f_i, (py_v, rs_v) in enumerate(zip(fv, rs["features"])):
                self.assertAlmostEqual(
                    py_v,
                    rs_v,
                    delta=1e-9,
                    msg=f"Feature mismatch for cand={cand.id} feature[{f_i}]={FEATURE_NAMES[f_i]}: py={py_v} rs={rs_v}",
                )
            py_raw = model.predict_raw(fv)
            py_score = model.predict_score_0_100(fv)
            py_top = model.explain_top_features(fv, k=3)
            self.assertAlmostEqual(py_raw, rs["raw_score"], delta=1e-6, msg=f"raw_score mismatch for {cand.id}")
            self.assertEqual(py_score, rs["score"], msg=f"score_0_100 mismatch for {cand.id}")
            self.assertEqual(len(py_top), len(rs["top_features"]))
            for (p_name, p_val), (r_name, r_val) in zip(py_top, rs["top_features"]):
                self.assertEqual(p_name, r_name)
                self.assertAlmostEqual(p_val, r_val, delta=1e-6)


if __name__ == "__main__":
    unittest.main()

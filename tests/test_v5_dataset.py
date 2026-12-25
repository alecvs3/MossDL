"""Unit tests for MossDL V5 unified dataset schema (v5_trajectory_v1) and agent harness."""
from __future__ import annotations

import copy
import hashlib
import math
from pathlib import Path
import tempfile
import unittest

from benchmark.explore_corpus.v5_agent_harness import (
    adversarial_oracle_labeler,
    classify_follow_terminal,
    format_candidate_table,
    normalize_hop_action,
    select_split_safe_convoluted_train_sites,
)
from benchmark.explore_corpus.v5_dataset import (
    SCHEMA_VERSION,
    build_candidate,
    build_hop,
    build_labels,
    build_record,
    build_terminal,
    build_terminal_link,
    compute_candidates_digest,
    extract_hop_features,
    format_dataset_summary,
    normalize_href_path_shape,
    read_jsonl,
    summarize_dataset,
    validate_record,
    write_jsonl,
)
from engine.button_follower import FollowResult
from engine.explore_features import FEATURE_COUNT, FEATURE_NAMES


def _sample_record(
    *,
    site_id: str = "site_mirrors_01",
    split: str = "train",
    with_labels: bool = True,
) -> dict:
    """Build a valid multi-hop, multi-valid mirror record for testing."""
    hop0_cands = [
        build_candidate(
            {
                "index": 0,
                "tag": "a",
                "text": "FAST DOWNLOAD NOW",
                "href": "https://ads.example.net/click?token=secret123&sig=deadbeef",
                "dom_region": "aside",
                "visible": True,
                "disabled": False,
                "in_shadow": False,
                "frame_index": -1,
                "bbox_width": 320.0,
                "bbox_height": 64.0,
                "bbox_top": 40.0,
                "above_fold": True,
                "newly_appeared": None,
                "became_enabled": None,
                "href_mutated": None,
                "id": "fake-ad-cta",
                "classes": ["ad-banner"],
            },
            hop_index=0,
        ),
        build_candidate(
            {
                "index": 1,
                "tag": "button",
                "text": "Show Download Mirrors",
                "href": "",
                "dom_region": "main",
                "visible": True,
                "disabled": False,
                "in_shadow": False,
                "frame_index": -1,
                "bbox_width": 220.0,
                "bbox_height": 44.0,
                "bbox_top": 240.0,
                "above_fold": True,
                "newly_appeared": None,
                "became_enabled": None,
                "href_mutated": None,
                "id": "show-mirrors",
                "classes": ["btn", "primary"],
            },
            hop_index=0,
        ),
    ]
    hop0_labels = (
        build_labels(valid_indices=[1], decoy_indices=[0], unknown_indices=[], candidate_ranks={"1": 1})
        if with_labels
        else None
    )
    hop0 = build_hop(
        hop_index=0,
        page_url="https://files.example.org/pack/mod-v2?session=xyz#top",
        viewport_height=800,
        action="click",
        chosen_index=1,
        outcome="expanded_mirrors",
        candidates=hop0_cands,
        labels=hop0_labels,
        already_normalized=True,
    )

    hop1_cands = [
        build_candidate(
            {
                "index": 0,
                "tag": "a",
                "text": "Mirror 1 — Direct Download (18 MB)",
                "href": "https://cdn1.example.org/files/modpack-v2.zip?token=tok1",
                "dom_region": "main",
                "visible": True,
                "disabled": False,
                "in_shadow": False,
                "frame_index": -1,
                "bbox_width": 280.0,
                "bbox_height": 42.0,
                "bbox_top": 310.0,
                "above_fold": True,
                "newly_appeared": True,
                "became_enabled": False,
                "href_mutated": False,
                "id": "mirror-1",
            },
            hop_index=1,
        ),
        build_candidate(
            {
                "index": 1,
                "tag": "a",
                "text": "Mirror 2 — EU Backup (18 MB)",
                "href": "https://cdn2.example.org/files/modpack-v2.zip?token=tok2",
                "dom_region": "main",
                "visible": True,
                "disabled": False,
                "in_shadow": True,
                "frame_index": -1,
                "bbox_width": 280.0,
                "bbox_height": 42.0,
                "bbox_top": 365.0,
                "above_fold": True,
                "newly_appeared": True,
                "became_enabled": True,
                "href_mutated": True,
                "id": "mirror-2",
            },
            hop_index=1,
        ),
        build_candidate(
            {
                "index": 2,
                "tag": "a",
                "text": "Upgrade to Premium High-Speed",
                "href": "https://ads.example.net/premium?ref=99",
                "dom_region": "aside",
                "visible": True,
                "disabled": False,
                "in_shadow": False,
                "frame_index": -1,
                "bbox_width": 300.0,
                "bbox_height": 50.0,
                "bbox_top": 420.0,
                "above_fold": True,
                "newly_appeared": False,
                "became_enabled": False,
                "href_mutated": False,
            },
            hop_index=1,
        ),
    ]
    hop1_labels = (
        build_labels(
            valid_indices=[0, 1],
            decoy_indices=[2],
            unknown_indices=[],
            candidate_ranks={"0": 1, "1": 2},
        )
        if with_labels
        else None
    )
    hop1 = build_hop(
        hop_index=1,
        page_url="https://files.example.org/pack/mod-v2?session=xyz",
        viewport_height=800,
        action="click",
        chosen_index=0,
        outcome="download_captured",
        candidates=hop1_cands,
        labels=hop1_labels,
        already_normalized=True,
    )

    sha = hashlib.sha256(b"modpack-v2-payload").hexdigest()
    terminal = build_terminal(
        status="verified_download",
        terminal_links=[
            build_terminal_link(
                url="https://cdn1.example.org/files/modpack-v2.zip?token=tok1",
                filename="modpack-v2.zip",
                content_type="application/zip",
                size_bytes=18432,
                sha256=sha,
                equivalence_group="primary",
                verified=True,
                route_rank=1,
            ),
            build_terminal_link(
                url="https://cdn2.example.org/files/modpack-v2.zip?token=tok2",
                filename="modpack-v2.zip",
                content_type="application/zip",
                size_bytes=18432,
                sha256=sha,
                equivalence_group="primary",
                verified=True,
                route_rank=2,
            ),
        ],
        total_hops=2,
        consequential_clicks=2,
        needed_browser=True,
        notes="verified two equivalent mirrors",
    )
    return build_record(
        site_id=site_id,
        source="v5_clearcote_harness",
        split=split,
        start_url="https://files.example.org/pack/mod-v2?session=xyz",
        method_tier="clearcote",
        annotator="harness_oracle",
        hops=[hop0, hop1],
        terminal=terminal,
        elapsed_ms=1420.5,
        recorded_at_utc="2026-12-20T08:00:00Z",
    )


class TestV5DatasetSchema(unittest.TestCase):
    def test_valid_multi_mirror_record_and_deterministic_id(self) -> None:
        rec1 = _sample_record()
        rec2 = _sample_record()
        self.assertEqual(rec1["schema_version"], SCHEMA_VERSION)
        self.assertEqual(rec1["record_id"], rec2["record_id"])
        self.assertEqual(len(rec1["record_id"]), 64)
        self.assertEqual(validate_record(rec1, train_only=True), [])
        # Query params and fragments must be stripped automatically.
        self.assertNotIn("?", rec1["start_url_redacted"])
        self.assertNotIn("#", rec1["hops"][0]["page_url_redacted"])
        self.assertNotIn("?", rec1["terminal"]["terminal_links"][0]["url_redacted"])

    def test_multipart_package_terminal_groups(self) -> None:
        rec = _sample_record(site_id="site_multipart_01")
        rec["terminal"] = build_terminal(
            status="multipart_package",
            terminal_links=[
                build_terminal_link(
                    url="https://host.example.org/dl/game.part1.rar?sig=aaa",
                    filename="game.part1.rar",
                    content_type="application/vnd.rar",
                    size_bytes=1048576,
                    equivalence_group="part_1",
                    verified=True,
                    route_rank=1,
                ),
                build_terminal_link(
                    url="https://host.example.org/dl/game.part2.rar?sig=bbb",
                    filename="game.part2.rar",
                    content_type="application/vnd.rar",
                    size_bytes=524288,
                    equivalence_group="part_2",
                    verified=True,
                    route_rank=1,
                ),
            ],
            total_hops=2,
            consequential_clicks=2,
            needed_browser=True,
            notes="2-part archive",
        )
        self.assertEqual(validate_record(rec), [])

    def test_candidates_digest_binding_detects_tampering(self) -> None:
        rec = _sample_record()
        hop0 = rec["hops"][0]
        self.assertEqual(hop0["candidates_digest"], compute_candidates_digest(hop0["candidates"]))

        tampered = copy.deepcopy(rec)
        tampered["hops"][0]["candidates"][0]["text"] = "TAMPERED TEXT"
        errs = validate_record(tampered)
        self.assertTrue(any("candidates_digest" in e for e in errs), errs)

    def test_rejects_overlapping_label_indices(self) -> None:
        rec = _sample_record()
        rec["hops"][1]["labels"] = build_labels(valid_indices=[0, 1], decoy_indices=[1, 2], unknown_indices=[])
        errs = validate_record(rec)
        self.assertTrue(any("overlap" in e for e in errs), errs)

        rec2 = _sample_record()
        rec2["hops"][1]["labels"] = build_labels(valid_indices=[0], decoy_indices=[2], unknown_indices=[0])
        errs2 = validate_record(rec2)
        self.assertTrue(any("valid_indices and unknown_indices overlap" in e for e in errs2), errs2)

        rec3 = _sample_record()
        rec3["hops"][1]["labels"] = build_labels(valid_indices=[0], decoy_indices=[2], unknown_indices=[2])
        errs3 = validate_record(rec3)
        self.assertTrue(any("decoy_indices and unknown_indices overlap" in e for e in errs3), errs3)

    def test_rejects_out_of_bounds_and_duplicate_indices_and_bad_ranks(self) -> None:
        rec = _sample_record()
        rec["hops"][0]["labels"] = build_labels(valid_indices=[1, 99], decoy_indices=[0], unknown_indices=[])
        errs = validate_record(rec)
        self.assertTrue(any("out of bounds" in e for e in errs), errs)

        rec_dup = _sample_record()
        rec_dup["hops"][0]["labels"] = build_labels(valid_indices=[1, 1], decoy_indices=[0], unknown_indices=[])
        errs_dup = validate_record(rec_dup)
        self.assertTrue(any("duplicate index" in e for e in errs_dup), errs_dup)

        rec_rank = _sample_record()
        rec_rank["hops"][1]["labels"] = build_labels(
            valid_indices=[0, 1],
            decoy_indices=[2],
            unknown_indices=[],
            candidate_ranks={"2": 1},  # index 2 is a decoy, not in valid_indices!
        )
        errs_rank = validate_record(rec_rank)
        self.assertTrue(any("must be in valid_indices" in e for e in errs_rank), errs_rank)

    def test_rejects_unredacted_query_secrets_and_credentials(self) -> None:
        rec = _sample_record()
        rec["start_url_redacted"] = "https://files.example.org/pack?token=supersecret"
        errs = validate_record(rec)
        self.assertTrue(any("start_url_redacted" in e and "query" in e for e in errs), errs)

        rec2 = _sample_record()
        rec2["hops"][0]["page_url_redacted"] = "https://user:pass@files.example.org/pack"
        errs2 = validate_record(rec2)
        self.assertTrue(any("credentials" in e for e in errs2), errs2)

        rec3 = _sample_record()
        rec3["terminal"]["terminal_links"][0]["url_redacted"] = "https://cdn1.example.org/f.zip?x-amz-signature=abc"
        errs3 = validate_record(rec3)
        self.assertTrue(any("terminal_links[0].url_redacted" in e for e in errs3), errs3)

        rec4 = _sample_record()
        rec4["hops"][0]["candidates"][0]["href_path_shape"] = "/dl?token=leak"
        rec4["hops"][0]["candidates_digest"] = compute_candidates_digest(rec4["hops"][0]["candidates"])
        errs4 = validate_record(rec4)
        self.assertTrue(any("href_path_shape" in e for e in errs4), errs4)

    def test_rejects_invalid_enums_and_non_train_split(self) -> None:
        rec = _sample_record(split="val")
        self.assertEqual(validate_record(rec, train_only=False), [])
        self.assertTrue(any("split='train'" in e for e in validate_record(rec, train_only=True)))

        bad = _sample_record()
        bad["schema_version"] = "v4_old"
        bad["method_tier"] = "magic_browser"
        bad["hops"][0]["action"] = "teleport"
        bad["terminal"]["status"] = "maybe_ok"
        errs = validate_record(bad)
        self.assertTrue(any("schema_version" in e for e in errs))
        self.assertTrue(any("method_tier" in e for e in errs))
        self.assertTrue(any("action" in e for e in errs))
        self.assertTrue(any("terminal.status" in e for e in errs))

    def test_href_path_shape_redacts_long_tokens_and_preserves_extensions(self) -> None:
        shape1 = normalize_href_path_shape("https://cdn.example.org/d/9f86d081884c7d659a2feaa0c55ad015/mod.zip?sig=1")
        self.assertEqual(shape1, "/d/<token>/mod.zip")
        shape2 = normalize_href_path_shape("https://cdn.example.org/file/12345678.rar?token=abc")
        self.assertEqual(shape2, "/file/<num>.rar")

    def test_36_feature_extract_page_features_parity(self) -> None:
        rec = _sample_record()
        self.assertEqual(FEATURE_COUNT, 36)
        feats_h1 = extract_hop_features(rec["hops"][1], page_title="Download modpack-v2.zip")
        self.assertEqual(len(feats_h1), 3)
        for row in feats_h1:
            self.assertEqual(len(row), 36)
            self.assertTrue(all(math.isfinite(v) for v in row))

        # Check live temporal diff features mapped cleanly into the 36-feature vector
        idx_newly = FEATURE_NAMES.index("newly_appeared")
        idx_enabled = FEATURE_NAMES.index("became_enabled")
        idx_mutated = FEATURE_NAMES.index("href_mutated")
        idx_hop = FEATURE_NAMES.index("hop_index_norm")
        idx_fold = FEATURE_NAMES.index("above_fold")

        self.assertEqual(feats_h1[0][idx_newly], 1.0)
        self.assertEqual(feats_h1[1][idx_enabled], 1.0)
        self.assertEqual(feats_h1[1][idx_mutated], 1.0)
        self.assertGreater(feats_h1[1][idx_hop], 0.0)
        self.assertEqual(feats_h1[0][idx_fold], 1.0)

    def test_jsonl_roundtrip_and_summarize_dataset(self) -> None:
        rec1 = _sample_record(site_id="site_a")
        rec2 = _sample_record(site_id="site_b", with_labels=False)

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "v5_test.jsonl"
            written = write_jsonl(p, [rec1, rec2], validate=True, train_only=True)
            self.assertEqual(written, 2)

            loaded = read_jsonl(p, validate=True, train_only=True)
            self.assertEqual(loaded, [rec1, rec2])

            # Invalid record rejected on write
            bad = copy.deepcopy(rec1)
            bad["terminal"]["status"] = "invalid_status"
            with self.assertRaises(ValueError):
                write_jsonl(p, [bad], validate=True)

        summary = summarize_dataset([rec1, rec2])
        self.assertEqual(summary["total_records"], 2)
        self.assertEqual(summary["valid_records"], 2)
        self.assertEqual(summary["invalid_records"], 0)
        self.assertEqual(summary["total_hops"], 4)
        self.assertEqual(summary["total_candidates"], 10)
        self.assertEqual(summary["labeled_hops"], 2)
        # Hop 0: 1 valid * 1 decoy = 1 pair; Hop 1: 2 valid * 1 decoy = 2 pairs -> total 3 pairs
        self.assertEqual(summary["labeled_pairs"], 3)
        self.assertEqual(summary["feature_parity_pass_hops"], 4)
        self.assertEqual(summary["feature_parity_total_hops"], 4)
        self.assertEqual(summary["live_feature_coverage"]["newly_appeared_true"], 4)
        self.assertEqual(summary["live_feature_coverage"]["became_enabled_true"], 2)
        self.assertEqual(summary["live_feature_coverage"]["href_mutated_true"], 2)
        self.assertEqual(summary["live_feature_coverage"]["in_shadow_true"], 2)

        text = format_dataset_summary(summary)
        self.assertIn("v5_trajectory_v1", text)
        self.assertIn("36-Feat Parity: 4/4", text)


class TestV5AgentHarnessHelpers(unittest.TestCase):
    def test_normalize_hop_action(self) -> None:
        self.assertEqual(normalize_hop_action("click_candidate"), "click")
        self.assertEqual(normalize_hop_action("countdown_wait"), "wait_countdown")
        self.assertEqual(normalize_hop_action("plugin_handoff"), "handoff")
        self.assertEqual(normalize_hop_action("unknown_action"), "stop")

    def test_classify_follow_terminal(self) -> None:
        dl_res = FollowResult(
            start_url="https://ex.org/p",
            direct_url="https://cdn.ex.org/file.zip?sig=secret",
            filename="file.zip",
            outcome="download_captured",
        )
        status, links, _ = classify_follow_terminal(dl_res)
        self.assertEqual(status, "observed_download")
        self.assertFalse(links[0]["verified"])
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0]["url_redacted"], "https://cdn.ex.org/file.zip")

        gate_res = FollowResult(start_url="https://ex.org/p", captcha=True, captcha_evidence="turnstile")
        status_g, links_g, _ = classify_follow_terminal(gate_res)
        self.assertEqual(status_g, "captcha_gate")
        self.assertEqual(links_g, [])

        handoff_res = FollowResult(
            start_url="https://ex.org/p",
            final_url="https://mediafire.com/file/abc/mod.zip",
            plugin_provider="mediafire",
        )
        status_h, links_h, _ = classify_follow_terminal(handoff_res)
        self.assertEqual(status_h, "provider_handoff")
        self.assertEqual(links_h[0]["host"], "mediafire.com")

    def test_adversarial_oracle_labeler_all_scenarios(self) -> None:
        # 1. countdown_decoy
        hop_cd = build_hop(
            hop_index=0,
            page_url="http://127.0.0.1:8080/countdown_decoy",
            candidates=[
                {"index": 0, "tag": "a", "id": "fake-ad-cta", "text": "FAST DOWNLOAD NOW", "href": "/ad-redirect"},
                {"index": 1, "tag": "button", "id": "real-dl", "text": "Download File (12 KB)", "href": ""},
            ],
        )
        lbl_cd = adversarial_oracle_labeler("countdown_decoy")(hop_cd, 0)
        self.assertEqual(lbl_cd["valid_indices"], [1])
        self.assertEqual(lbl_cd["decoy_indices"], [0])

        # 2. accordion_mirrors (multi-valid mirrors!)
        hop_am = build_hop(
            hop_index=1,
            page_url="http://127.0.0.1:8080/accordion_mirrors",
            candidates=[
                {"index": 0, "tag": "button", "id": "show-mirrors", "text": "Show Download Mirrors", "href": ""},
                {"index": 1, "tag": "a", "id": "mirror-1", "text": "Mirror 1 — Direct Download", "href": "/files/modpack-v2.zip"},
                {"index": 2, "tag": "a", "id": "mirror-2", "text": "Mirror 2 — EU Backup", "href": "/files/modpack-v2.zip?mirror=2"},
            ],
        )
        lbl_am = adversarial_oracle_labeler("accordion_mirrors")(hop_am, 1)
        self.assertEqual(lbl_am["valid_indices"], [1, 2])
        self.assertEqual(lbl_am["unknown_indices"], [0])
        self.assertEqual(lbl_am["candidate_ranks"], {"1": 1, "2": 2})

        # 3. shadow_href_mutate
        hop_sh = build_hop(
            hop_index=1,
            page_url="http://127.0.0.1:8080/shadow_href_mutate",
            candidates=[
                {"index": 0, "tag": "button", "id": "gen-link", "text": "Link Generated", "href": "", "in_shadow": True},
                {"index": 1, "tag": "a", "id": "shadow-dl", "text": "Download Ready (15 KB)", "href": "/files/shadow-payload.zip", "in_shadow": True},
            ],
        )
        lbl_sh = adversarial_oracle_labeler("shadow_href_mutate")(hop_sh, 1)
        self.assertEqual(lbl_sh["valid_indices"], [1])
        self.assertEqual(lbl_sh["unknown_indices"], [0])

    def test_format_candidate_table_and_split_safe_convoluted_selection(self) -> None:
        table = format_candidate_table({
            "url_redacted": "https://example.org/mod",
            "page_title": "Mod Page",
            "viewport_height": 800,
            "elapsed_ms": 120.0,
            "candidates": [
                {
                    "index": 0,
                    "tag": "button",
                    "text": "Download Now",
                    "href_host": "example.org",
                    "visible": True,
                    "disabled": False,
                    "in_shadow": False,
                    "above_fold": True,
                    "bbox": {"width": 200, "height": 40, "top": 100},
                }
            ],
        })
        self.assertIn("Download Now", table)
        self.assertIn("200x40@100", table)

        train_sites = select_split_safe_convoluted_train_sites(5)
        self.assertGreater(len(train_sites), 0)
        self.assertLessEqual(len(train_sites), 5)
        self.assertTrue(all(s["split"] == "train" for s in train_sites))


if __name__ == "__main__":
    unittest.main()

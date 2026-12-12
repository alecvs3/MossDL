"""Unit tests for Explore v2 corpus, snapshot recorder, plugin-gap analyzer, and eval runner."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from benchmark.explore_corpus import (
    DEFAULT_CORPUS_PATH,
    CorpusValidationError,
    PluginGapAnalyzer,
    PluginIndexMatcher,
    SnapshotRecorder,
    corpus_stats,
    generate_synthetic_snapshot,
    load_corpus,
    run_evaluation,
    validate_corpus,
)


class TestExploreCorpusLoader(unittest.TestCase):
    def test_real_corpus_passes_strict_validation(self) -> None:
        report = validate_corpus(DEFAULT_CORPUS_PATH, min_domains=260, check_ratios=True, raise_on_error=True)
        self.assertTrue(report.ok)
        self.assertGreaterEqual(report.unique_domains, 260)
        self.assertEqual(report.unique_domains, report.total_entries)
        self.assertEqual(report.split_counts["train"], 140)
        self.assertEqual(report.split_counts["val"], 55)
        self.assertEqual(report.split_counts["frozen_holdout"], 85)

        norm_ratio = report.tier_counts["normal"] / report.total_entries
        hard_ratio = report.tier_counts["hard_chain"] / report.total_entries
        self.assertAlmostEqual(norm_ratio, 0.40, delta=0.05)
        self.assertAlmostEqual(hard_ratio, 0.60, delta=0.05)

    def test_zero_domain_overlap_across_splits(self) -> None:
        train_domains = {e.domain for e in load_corpus(split="train")}
        val_domains = {e.domain for e in load_corpus(split="val")}
        hold_domains = {e.domain for e in load_corpus(split="frozen_holdout")}

        self.assertEqual(len(train_domains & val_domains), 0)
        self.assertEqual(len(train_domains & hold_domains), 0)
        self.assertEqual(len(val_domains & hold_domains), 0)
        self.assertGreaterEqual(len(train_domains | val_domains | hold_domains), 260)

    def test_load_corpus_filters_and_stats(self) -> None:
        entries = load_corpus(split="val", tier="hard_chain", limit=10)
        self.assertEqual(len(entries), 10)
        self.assertTrue(all(e.split == "val" and e.tier == "hard_chain" for e in entries))
        stats = corpus_stats(load_corpus())
        self.assertEqual(stats["total"], 280)
        self.assertEqual(stats["unique_domains"], 280)
        self.assertIn("official_installer", stats["by_archetype"])
        self.assertIn("shortlink_to_supported_host", stats["by_archetype"])

    def test_validation_rejects_split_overlap_and_bad_enums(self) -> None:
        bad_entries = [
            {
                "id": "a-1",
                "domain": "example.org",
                "url": "https://example.org/dl",
                "split": "train",
                "tier": "normal",
                "archetype": "official_installer",
                "expected_outcome": "direct_file",
                "chain_depth_estimate": 1,
            },
            {
                "id": "b-1",
                "domain": "example.org",
                "url": "https://example.org/other",
                "split": "frozen_holdout",
                "tier": "hard_chain",
                "archetype": "bad_archetype",
                "expected_outcome": "direct_file",
                "chain_depth_estimate": 9,
            },
        ]
        with self.assertRaises(CorpusValidationError) as ctx:
            validate_corpus(bad_entries, min_domains=250, check_ratios=False, raise_on_error=True)
        joined = " | ".join(ctx.exception.errors)
        self.assertIn("overlaps splits", joined)
        self.assertIn("invalid archetype", joined)
        self.assertIn("chain_depth_estimate", joined)
        self.assertIn("unique domains", joined)

    def test_validation_rejects_url_domain_mismatch(self) -> None:
        entries = [
            {
                "id": "m-1",
                "domain": "alpha.org",
                "url": "https://beta.org/file.zip",
                "split": "train",
                "tier": "normal",
                "archetype": "official_installer",
                "expected_outcome": "direct_file",
                "chain_depth_estimate": 1,
            }
        ]
        report = validate_corpus(entries, min_domains=1, check_ratios=False, raise_on_error=False)
        self.assertFalse(report.ok)
        self.assertTrue(any("does not match domain" in e for e in report.errors))


class TestSnapshotRecorder(unittest.TestCase):
    def test_snapshot_round_trip_and_element_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            recorder = SnapshotRecorder(Path(tmp))
            snap = generate_synthetic_snapshot(
                "va-001",
                "https://putty.org/download.html",
                tier="normal",
                archetype="official_installer",
                filename="putty-64bit-installer.msi",
                include_ads=True,
                extract_elements=True,
            )
            self.assertGreater(len(snap.elements), 0)
            self.assertGreater(len(snap.candidates), 0)

            meta_path = recorder.save(snap)
            self.assertTrue(meta_path.is_file())
            self.assertTrue(recorder.exists("va-001"))
            self.assertEqual(recorder.list_ids(), ["va-001"])

            loaded = recorder.load("va-001")
            self.assertEqual(loaded.site_id, "va-001")
            self.assertEqual(loaded.url, snap.url)
            self.assertEqual(loaded.status, 200)
            self.assertEqual(loaded.headers.get("x-fixture"), "synthetic")
            self.assertEqual(loaded.html, snap.html)
            self.assertEqual(len(loaded.elements), len(snap.elements))
            self.assertEqual(len(loaded.candidates), len(snap.candidates))

    def test_record_from_html_persists_gzip_and_meta(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            recorder = SnapshotRecorder(Path(tmp))
            html = (
                "<html><head><title>Mirror</title></head><body>"
                "<a class='btn-download' href='https://mega.nz/file/abc#key'>Download Archive (200 MB)</a>"
                "</body></html>"
            )
            snap = recorder.record_from_html("tr-099", "https://example-hub.test/pack", html)
            self.assertTrue((Path(tmp) / "tr-099.html.gz").is_file())
            self.assertTrue((Path(tmp) / "tr-099.meta.json").is_file())
            self.assertTrue(any("mega.nz" in c.get("target_url", "") for c in snap.candidates))


class TestPluginGapAnalyzer(unittest.TestCase):
    def test_matcher_against_real_plugins_index(self) -> None:
        matcher = PluginIndexMatcher()
        matched_mega, pid_mega = matcher.match("https://mega.nz/file/abc#xyz")
        self.assertTrue(matched_mega)
        self.assertEqual(pid_mega, "mega")

        matched_mf, pid_mf = matcher.match("www.mediafire.com")
        self.assertTrue(matched_mf)
        self.assertEqual(pid_mf, "mediafire")

        matched_sp, pid_sp = matcher.match("contoso.sharepoint.com")
        self.assertTrue(matched_sp)
        self.assertEqual(pid_sp, "onedrive")

        matched_rg, pid_rg = matcher.match("rapidgator.net")
        self.assertFalse(matched_rg)
        self.assertIsNone(pid_rg)

    def test_gap_ranking_and_markdown_json_output(self) -> None:
        class _StubManager:
            def provider_for(self, url: str) -> str:
                if "customhost.example" in url:
                    return "custom_plugin"
                return "generic"

        analyzer = PluginGapAnalyzer(plugin_manager=_StubManager())
        eval_results = [
            {"site_id": "s1", "domain": "hub1.test", "terminal_host": "rapidgator.net", "terminal_url": "https://rapidgator.net/f/1", "outcome": "stopped_interstitial", "resolution_succeeded": False},
            {"site_id": "s2", "domain": "hub2.test", "terminal_host": "rapidgator.net", "terminal_url": "https://rapidgator.net/f/2", "outcome": "stopped_interstitial", "resolution_succeeded": False},
            {"site_id": "s3", "domain": "hub3.test", "terminal_host": "rapidgator.net", "terminal_url": "https://rapidgator.net/f/3", "outcome": "stopped_interstitial", "resolution_succeeded": False},
            {"site_id": "s4", "domain": "hub4.test", "terminal_host": "nitroflare.com", "terminal_url": "https://nitroflare.com/v/4", "outcome": "captcha_gate", "resolution_succeeded": False},
            {"site_id": "s5", "domain": "hub5.test", "terminal_host": "mega.nz", "terminal_url": "https://mega.nz/file/5", "outcome": "provider_handoff", "resolution_succeeded": True},
            {"site_id": "s6", "domain": "hub6.test", "terminal_host": "gofile.io", "terminal_url": "https://gofile.io/d/6", "outcome": "hop_error:TimeoutError", "resolution_succeeded": False, "error": "timeout"},
            {"site_id": "s7", "domain": "hub7.test", "terminal_host": "customhost.example", "terminal_url": "https://customhost.example/d/7", "outcome": "provider_handoff", "resolution_succeeded": True},
        ]
        report = analyzer.analyze(eval_results)
        self.assertEqual(report["summary"]["unique_missing_hosts"], 2)
        self.assertEqual(report["missing_hosts"][0]["host"], "rapidgator.net")
        self.assertEqual(report["missing_hosts"][0]["count"], 3)
        self.assertEqual(report["missing_hosts"][0]["suggested_priority"], "P1")
        self.assertEqual(report["missing_hosts"][1]["host"], "nitroflare.com")

        self.assertEqual(len(report["broken_supported_hosts"]), 1)
        self.assertEqual(report["broken_supported_hosts"][0]["plugin_id"], "gofile")
        self.assertEqual(report["broken_supported_hosts"][0]["failed_hits"], 1)

        healthy_ids = {h["plugin_id"] for h in report["healthy_supported_hosts"]}
        self.assertIn("mega", healthy_ids)
        self.assertIn("custom_plugin", healthy_ids)

        as_json = json.loads(PluginGapAnalyzer.to_json(report))
        self.assertEqual(as_json["summary"]["with_terminal_host"], 7)

        md = PluginGapAnalyzer.to_markdown(report)
        self.assertIn("`rapidgator.net`", md)
        self.assertIn("`gofile`", md)
        self.assertIn("Missing Terminal Hosts", md)


class TestEvalCorpusOffline(unittest.TestCase):
    def test_offline_eval_runner_per_tier_and_plugin_gap(self) -> None:
        val_entries = load_corpus(split="val")
        normal_sample = [e for e in val_entries if e.tier == "normal"][:2]
        hard_sample = [e for e in val_entries if e.tier == "hard_chain"][:2]
        selected = normal_sample + hard_sample

        with tempfile.TemporaryDirectory() as tmp:
            snap_dir = Path(tmp) / "snapshots"
            recorder = SnapshotRecorder(snap_dir)
            for e in selected:
                th = e.expected_terminal_host or ("mega.nz" if e.tier == "hard_chain" else None)
                snap = generate_synthetic_snapshot(
                    e.id,
                    e.url,
                    tier=e.tier,
                    archetype=e.archetype,
                    terminal_host=th,
                )
                recorder.save(snap)

            report = run_evaluation(
                split="val",
                mode="offline",
                snapshots_dir=snap_dir,
            )
            summary = report["summary"]
            self.assertEqual(summary["overall"]["evaluated"], 4)
            self.assertEqual(summary["overall"]["missing_snapshots"], len(val_entries) - 4)
            self.assertIn("normal", summary["by_tier"])
            self.assertIn("hard_chain", summary["by_tier"])
            self.assertGreater(summary["overall"]["discovery_rate"], 0.5)
            self.assertIn("plugin_gap", summary)


if __name__ == "__main__":
    unittest.main()

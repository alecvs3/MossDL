"""Regression cases from live Explore runs, with no network or recorded URLs."""
import unittest
from unittest.mock import patch

from benchmark.explore_corpus.compare_runs import compare
from benchmark.explore_corpus import live_runner
from engine.dom_cleaner import CleanedElement
from engine.element_scorer import ElementScorer
from engine.explore_orchestrator import _parse_html, orchestrate_explore, rank_page_links
from engine.explore_state_machine import compute_confidence_margin
from engine.page_state_detector import is_monetized_gate_host
from engine.shortlink_resolver import RecursiveShortlinkResolver


class ExploreRoutingTests(unittest.TestCase):
    def test_gate_on_dns_boundary_before_network(self):
        self.assertFalse(is_monetized_gate_host("https://notlinkvertise.com/linkvertise.com"))
        self.assertFalse(is_monetized_gate_host("https://linkvertise.com.example.org/"))
        with patch("engine.explore_orchestrator.route_http.urlopen") as fetch:
            result = orchestrate_explore("https://go.linkvertise.com/a")
        fetch.assert_not_called()
        self.assertTrue(result["gated"])
        self.assertEqual(result["gate_type"], "monetized_ad_gate")

    def test_continue_control_matches_declared_destination(self):
        url = "https://site.test/go?url=https%3A%2F%2Fhost.test%2Fnext"
        html = ('<a href="https://ad.test/go">Continue to your file &rarr;</a>'
                '<a href="https://host.test/next">Continue to your file &rarr;</a>')
        final = "https://site.test/serve?id=123"
        items, _ = rank_page_links(_parse_html(html, final), html, final, contextual=True, original_url=url)
        self.assertEqual(items[0].target_url, "https://host.test/next")
        self.assertGreater(items[0].score, items[1].score)

    def test_intermediate_navigation(self):
        choose = RecursiveShortlinkResolver()._choose_best_target
        page = "https://site.test/download"
        edition = "https://www.site.test/edition.php?id=5"
        links = [page + "#top", "https://facebook.com/post", "https://docs.github.com/guide"]
        self.assertIsNone(choose(links, page))
        links.extend(["https://sponsor.test/banner", edition])
        self.assertEqual(choose(links, page), edition)
        file = "https://mirror.test/release.iso"
        self.assertEqual(choose(links + [file], page), file)

    def test_preview_does_not_block_render_or_beat_control(self):
        preview = CleanedElement("a", "Preview", "https://site.test/preview.jpg")
        button = CleanedElement("button", "Download", "")
        items = ElementScorer.score_all([preview], "https://site.test")
        self.assertTrue(compute_confidence_margin(items, has_scripts=True)["low_confidence"])
        with patch("engine.rust_orchestrator.rust_explore_rank", return_value=None):
            fallback = ElementScorer.score_all([preview, button], "https://site.test", use_rust=False)
            self.assertEqual(fallback[0].text, "Download")
        for native in (True, False):
            items = ElementScorer.score_all([preview, button], "https://site.test", use_rust=native)
            self.assertEqual(items[0].text, "Download")
            self.assertLessEqual(items[1].score, 35)


class ExploreWorkflowTests(unittest.TestCase):
    def test_gates_are_not_gains_and_holdout_is_rejected(self):
        def report(status, split="train"):
            return {"outcomes": [dict(id="x", status=status, split=split)]}

        before = report("bucket_c_mechanics")
        after = report("bucket_d_gate")
        data = compare(before, after)["train"]
        self.assertEqual(data["routes_by_run"], [0, 0])
        self.assertEqual(data["new_gates"], ["x"])
        self.assertEqual(data["gains"], [])
        with self.assertRaises(ValueError):
            compare(before, report("pass_direct", "frozen_holdout"))
        with self.assertRaises(ValueError):
            compare(before, {"outcomes": [dict(id="other", status="pass_direct", split="train")]})

    def test_suspect_baseline_is_flagged_without_erasing_the_loss(self):
        before = dict(id="x", split="train", status="pass_direct", resolved_url="https://ad.test/script.js?v=1")
        after = dict(before, status="bucket_a_ranking", hop_trace=["preview:retry_source"])
        data = compare({"outcomes": [before]}, {"outcomes": [after]})["train"]
        self.assertEqual(data["losses"], ["x"])
        self.assertIn("x", data["suspect_baseline_losses"])
        self.assertEqual(data["review_queue"][0]["reason"], "preview selected")

    def test_only_exercised_providers_count_towards_health(self):
        def outcome(site, status, provider=None, succeeded=False):
            return live_runner.LiveSiteOutcome(
                site, "train", "site.test", "https://site.test/", "fixture", "direct_file", None,
                status, matched_plugin=provider, plugin_succeeded=succeeded, terminal_host=site + ".test",
            )

        rows = [outcome("direct", "pass_direct"), outcome("matched", "pass_plugin", "matched"),
                outcome("resolved", "pass_plugin", "resolved", True), outcome("gate", "bucket_d_gate"),
                outcome("missing", "bucket_b_plugin_gap")]
        with patch.object(live_runner, "load_corpus", return_value=rows), patch.object(
            live_runner, "_evaluate_one_site", side_effect=lambda entry, **kwargs: entry
        ):
            report = live_runner.run_live_suite(splits=["train"], use_browser=False, record_snapshots=False)
        self.assertEqual(report["route_rate"], 0.6)
        self.assertEqual(report["handoffs_only"], 1)
        self.assertEqual(report["plugin_results"], 1)
        summary = report["plugin_gap"]["summary"]
        self.assertEqual(summary["unsupported_hits"], 1)
        self.assertEqual(summary["unique_healthy_hosts"], 1)
        self.assertEqual(summary["broken_supported_hits"], 0)

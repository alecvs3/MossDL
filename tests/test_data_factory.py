"""Unit tests for the MossDL Web Intelligence Data Factory (Phase 1 + Phase 2)."""
from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path

from scripts.data_factory.harvesters import apply_weak_oracle_label, extract_structural_signals, promote_trace
from scripts.data_factory.judge_queue import export_judge_batch, ingest_verdicts, status_report
from scripts.data_factory.seeds import expand_regex_hosts
from scripts.data_factory.store import (
    DataFactoryStore,
    assign_leakproof_split,
    compute_dom_simhash,
    tokenize_url_query,
)


class DataFactoryTests(unittest.TestCase):
    def test_tokenize_url_query_preserves_keys_and_strips_secrets(self) -> None:
        raw = "https://dl.example.com/get?token=a1b2c3d4e5f6g7h8&expires=1797728539&id=42"
        out = tokenize_url_query(raw)
        self.assertIn("token=<TOK_16>", out)
        self.assertIn("expires=<INT_10>", out)
        self.assertIn("id=<INT_2>", out)
        self.assertNotIn("a1b2c3d4e5f6g7h8", out)
        self.assertNotIn("1797728539", out)

    def test_dom_simhash_groups_identical_templates_and_leakproof_split(self) -> None:
        html_a = "<html><body><div class='ad-gate'><button id='submit-button' aria-disabled='true'>Loading</button></div></body></html>"
        html_b = "<html><body><div class='ad-gate'><button id='submit-button' aria-disabled='true'>Please wait</button></div></body></html>"
        self.assertEqual(compute_dom_simhash(html_a), compute_dom_simhash(html_b))
        # Same template cluster must always map to the same split across different domains
        s1 = assign_leakproof_split("cuttty.com", "ag_cuty_cluster")
        s2 = assign_leakproof_split("cutynow.com", "ag_cuty_cluster")
        self.assertEqual(s1, s2)
        self.assertIn(s1, ("train", "val", "frozen_holdout"))

    def test_expand_regex_hosts_handles_cuty_alternations(self) -> None:
        hosts = expand_regex_hosts("cutnet.net|(cutyion|cutynow|cuttlinks|cuttty).com|(exego|cety).app")
        self.assertEqual(
            hosts,
            ["cety.app", "cutnet.net", "cuttlinks.com", "cuttty.com", "cutyion.com", "cutynow.com", "exego.app"],
        )

    def test_structural_signals_catch_adlinkfly_antiadblock_clickjack_and_captcha(self) -> None:
        html = """
        <html><head><script>var app_vars = { force_disable_adblock: 1, counter_value: 8 };</script></head>
        <body>
          <div style="cursor: pointer; z-index: 9999; user-select: none;">overlay</div>
          <input name="cf-turnstile-response" value="">
          <div class="iconcaptcha-modal"></div>
        </body></html>
        """
        sigs = extract_structural_signals("https://brand-new-locker.xyz/Ab3d", html, ads_blocked=9, popups_blocked=2)
        self.assertTrue(sigs["has_adlinkfly_app_vars"])
        self.assertTrue(sigs["has_antiadblock_script_sig"])
        self.assertTrue(sigs["has_clickjack_overlay_style"])
        self.assertGreaterEqual(sigs["embedded_captcha_widget_count"], 2)

    def test_bundle_roundtrip_trace_promotion_and_agent_judge_loop(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            store = DataFactoryStore(root / "factory")

            # Create a synthetic explore_trace directory
            tdir = root / "trace_sample"
            tdir.mkdir()
            html_step = (
                "<html><body><h4>Continue with Ads</h4><p>Watch ads and complete captcha</p>"
                "<button id='submit-button' data-wait-for='ladder centratag' aria-disabled='true'>Loading</button></body></html>"
            )
            (tdir / "step_01_hop_2.html").write_text(html_step, encoding="utf-8")
            (tdir / "step_01_hop_2_candidates.json").write_text(
                json.dumps([
                    {
                        "id": "submit-button",
                        "tag": "button",
                        "text": "Loading",
                        "disabled": True,
                        "bbox_left": 100,
                        "bbox_top": 200,
                        "bbox_width": 180,
                        "bbox_height": 44,
                    }
                ]),
                encoding="utf-8",
            )
            (tdir / "trace.json").write_text(
                json.dumps({
                    "trace_id": "test_trace_001",
                    "kind": "follow",
                    "start_url": "https://ddlbase.com/post",
                    "final_url": "https://new-unknown-gate.xyz/jaZo?token=secret1234567890",
                    "outcome": "monetized_ad_gate",
                    "steps": [
                        {
                            "stage": "hop_2",
                            "url": "https://new-unknown-gate.xyz/jaZo?token=secret1234567890",
                            "html_file": "step_01_hop_2.html",
                            "candidates_file": "step_01_hop_2_candidates.json",
                            "meta": {"ads_blocked": 11, "popups_blocked": 1},
                        }
                    ],
                }),
                encoding="utf-8",
            )

            promo = promote_trace(store, tdir)
            self.assertEqual(promo["bundles_promoted"], 1)
            bid = promo["bundle_ids"][0]

            # Attach a tiny real PNG screenshot so PIL Set-of-Mark rendering is exercised
            from PIL import Image

            buf = io.BytesIO()
            Image.new("RGB", (640, 480), color=(240, 240, 240)).save(buf, format="PNG")
            bdir = Path(store.load_bundle_artifacts(bid)["row"]["bundle_path"])
            (bdir / "screenshot.png").write_bytes(buf.getvalue())
            with store._connect() as conn:
                conn.execute("UPDATE bundles SET has_screenshot = 1 WHERE bundle_id = ?", (bid,))

            # Export Agent Judge batch
            exp = export_judge_batch(store, limit=5, strategy="uncertainty")
            self.assertEqual(exp["count"], 1)
            manifest = json.loads(Path(exp["manifest_path"]).read_text(encoding="utf-8"))
            self.assertEqual(len(manifest["items"]), 1)
            self.assertIsNotNone(manifest["items"][0]["som_screenshot"])
            self.assertTrue(Path(manifest["items"][0]["som_screenshot"]).is_file())

            # Ingest Agent Judge verdict
            verdicts_file = Path(exp["manifest_path"]).parent / "verdicts.json"
            verdicts_file.write_text(
                json.dumps({
                    "batch_id": exp["batch_id"],
                    "verdicts": [
                        {
                            "bundle_id": bid,
                            "page_state": "monetized_ad_gate",
                            "secondary_states": ["captcha_challenge"],
                            "captcha_vendor": "none",
                            "download_method": "manual_ad_wall",
                            "best_action_ids": [],
                            "decoy_button_ids": ["submit-button"],
                            "confidence": 0.98,
                            "reasoning": "Ad-script gated disabled Loading button with Continue with Ads copy.",
                            "suggested_feature": "data_wait_for_attr_with_ads_blocked",
                        }
                    ],
                }),
                encoding="utf-8",
            )
            ing = ingest_verdicts(store, verdicts_file)
            self.assertEqual(ing["ingested"], 1)
            self.assertEqual(ing["disagreement_count"], 0)
            self.assertEqual(ing["suggested_features"], ["data_wait_for_attr_with_ads_blocked"])

            rep = status_report(store)
            self.assertEqual(rep["agent_judged_total"], 1)
            self.assertEqual(rep["v1_quota_progress"]["monetized_ad_gate"]["judged"], 1)


if __name__ == "__main__":
    unittest.main()

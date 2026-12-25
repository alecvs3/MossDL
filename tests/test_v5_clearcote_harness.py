"""Tests for MossDL V5 Pillar 2: Adversarial Clearcote Harness."""
from __future__ import annotations

import asyncio
import hashlib
import io
import os
import unittest
import urllib.error
import urllib.request
import zipfile

from benchmark.explore_corpus.v5_clearcote_harness import (
    SCENARIO_ORDER,
    SCENARIOS,
    AdversarialFixtureServer,
    evaluate_follow_result,
    format_summary_table,
    run_harness,
)
from engine.button_follower import FollowResult, Step


class TestAdversarialFixtureServer(unittest.TestCase):
    """Always-on fast unit tests for the local loopback HTTP fixture server."""

    def test_serves_all_four_fixtures_and_decoy(self) -> None:
        with AdversarialFixtureServer() as server:
            self.assertTrue(server.origin.startswith("http://127.0.0.1:"))
            expected_markers = {
                "/countdown_decoy": ("FAST DOWNLOAD NOW", 'id="real-dl"', "archive-countdown.zip"),
                "/accordion_mirrors": ('id="show-mirrors"', "Show Download Mirrors", "modpack-v2.zip"),
                "/shadow_href_mutate": ("attachShadow", 'id="gen-link"', "shadow-payload.zip"),
                "/captcha_gate": ("Verify you are human", "cf-turnstile", "challenges.cloudflare.com"),
                "/ad-redirect": ("Sponsored Offer", "decoy"),
            }
            for route, markers in expected_markers.items():
                with urllib.request.urlopen(server.url_for(route), timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIn("text/html", resp.headers.get("Content-Type", ""))
                    body = resp.read().decode("utf-8")
                    for marker in markers:
                        self.assertIn(marker, body, f"{marker!r} missing from {route}")

    def test_serves_deterministic_zip_payloads_with_matching_sha256(self) -> None:
        with AdversarialFixtureServer() as server:
            self.assertEqual(
                set(server.payloads.keys()),
                {
                    "/files/archive-countdown.zip",
                    "/files/modpack-v2.zip",
                    "/files/shadow-payload.zip",
                },
            )
            for route, spec in server.payloads.items():
                with urllib.request.urlopen(server.url_for(route), timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.headers.get("Content-Type"), "application/zip")
                    self.assertIn(
                        f'filename="{spec.filename}"',
                        resp.headers.get("Content-Disposition", ""),
                    )
                    self.assertEqual(resp.headers.get("X-Payload-Sha256"), spec.sha256)
                    data = resp.read()
                    self.assertEqual(len(data), len(spec.content))
                    self.assertEqual(hashlib.sha256(data).hexdigest(), spec.sha256)
                    # Verify valid ZIP structure
                    with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
                        self.assertEqual(len(zf.namelist()), 1)
                        self.assertIsNone(zf.testzip())

    def test_unknown_route_returns_404(self) -> None:
        with AdversarialFixtureServer() as server:
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(server.url_for("/does-not-exist"), timeout=5)
            try:
                self.assertEqual(ctx.exception.code, 404)
            finally:
                ctx.exception.close()

    def test_evaluate_follow_result_download_and_gate_contracts(self) -> None:
        with AdversarialFixtureServer() as server:
            dl_spec = SCENARIOS["countdown_decoy"]
            ok_res = FollowResult(
                start_url=server.url_for(dl_spec.route_path),
                final_url=server.url_for(dl_spec.route_path),
                direct_url=server.url_for("/files/archive-countdown.zip"),
                filename="archive-countdown.zip",
                hops=[Step(input_url=server.url_for(dl_spec.route_path), output_url=server.url_for("/files/archive-countdown.zip"), strategy="click")],
                outcome="direct",
            )
            ev = evaluate_follow_result(dl_spec, ok_res, server, 123.4, [])
            self.assertTrue(ev["passed"])
            self.assertEqual(ev["gaps"], [])
            self.assertEqual(ev["actual_sha256"], server.payloads["/files/archive-countdown.zip"].sha256)

            bad_res = FollowResult(
                start_url=server.url_for(dl_spec.route_path),
                final_url=server.url_for("/ad-redirect"),
                direct_url=None,
                outcome="no_buttons",
            )
            ev_bad = evaluate_follow_result(dl_spec, bad_res, server, 50.0, [])
            self.assertFalse(ev_bad["passed"])
            self.assertTrue(any("no direct_url" in g for g in ev_bad["gaps"]))

            gate_spec = SCENARIOS["captcha_gate"]
            gate_res = FollowResult(
                start_url=server.url_for(gate_spec.route_path),
                final_url=server.url_for(gate_spec.route_path),
                direct_url=None,
                captcha=True,
                gated=True,
                captcha_evidence="cf-turnstile",
                outcome="captcha",
            )
            ev_gate = evaluate_follow_result(gate_spec, gate_res, server, 80.0, ["https://challenges.cloudflare.com/turnstile/v0/mock-widget"])
            self.assertTrue(ev_gate["passed"])
            self.assertEqual(ev_gate["gaps"], [])

            table = format_summary_table({
                "clearcote_executable": "C:/mock/chrome.exe",
                "total": 2,
                "passed": 1,
                "failed": 1,
                "total_elapsed_ms": 203.4,
                "results": [ev, ev_bad],
            })
            self.assertIn("countdown_decoy", table)
            self.assertIn("PASS", table)
            self.assertIn("FAIL", table)


@unittest.skipUnless(
    os.environ.get("MOSSDL_TEST_CLEARCOTE_V5") == "1",
    "Set MOSSDL_TEST_CLEARCOTE_V5=1 to run real Clearcote integration tests",
)
class TestClearcoteV5HarnessIntegration(unittest.TestCase):
    """Opt-in real Clearcote integration test running real button_follower.follow()."""

    def test_run_harness_all_four_scenarios_in_clearcote(self) -> None:
        report = asyncio.run(run_harness())
        self.assertEqual(report["total"], len(SCENARIO_ORDER))
        names = [row["scenario"] for row in report["results"]]
        self.assertEqual(names, list(SCENARIO_ORDER))
        for row in report["results"]:
            self.assertGreater(row["elapsed_ms"], 0.0)
            self.assertTrue(row["url"].startswith("http://127.0.0.1:"))


if __name__ == "__main__":
    unittest.main()

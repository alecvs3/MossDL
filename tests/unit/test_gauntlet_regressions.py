"""Permanent regression tests promoted from Baseline Run 1 blind disasterpiece clusters."""

from __future__ import annotations

import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from engine.element_scorer import MatrixElement
from engine.explore_likely import star_likely
from engine.host_capability import HostCapabilityCache
from engine.reliability import FailureClass, RetryPolicy, attempts_for, classify_failure, decide_retry
from engine.rust_backend import signal_from_core_error
from engine.shortlinks import _safe_url
from engine.service import EngineService
from engine.secrets import InMemorySecretBackend, SecretManager


class GauntletRegressionTests(unittest.TestCase):
    def test_cluster1_plain_403_not_rate_limited_20x_storm(self) -> None:
        sig = signal_from_core_error("THROTTLED:403:0.000")
        self.assertIsNotNone(sig)
        assert sig is not None
        self.assertEqual(sig.category, "terminal")
        err = RuntimeError("THROTTLED:403:0.000")
        err.transport_signal = sig  # type: ignore[attr-defined]
        self.assertEqual(classify_failure(err, 403), FailureClass.EXPIRED_URL)
        pol = RetryPolicy(max_attempts=attempts_for(403, 4, 0))
        self.assertTrue(decide_retry(err, 0, pol, 403).retry)
        self.assertFalse(decide_retry(err, 1, pol, 403).retry)

        # True 403 rate-limit text with Retry-After still stays throttle.
        sig_rl = signal_from_core_error("THROTTLED:403:5.000 Too many connections")
        assert sig_rl is not None
        self.assertEqual(sig_rl.category, "throttle")

    def test_cluster1_ephemeral_cookie_preserved_in_memory_not_sqlite(self) -> None:
        with TemporaryDirectory() as td:
            svc = EngineService(data_dir=Path(td) / "engine")
            svc.secrets = SecretManager(InMemorySecretBackend())
            try:
                created = svc.dispatch("add_task", {
                    "url": "http://127.0.0.1:9999/blob",
                    "destination": str(Path(td) / "dl"),
                    "request_headers": {"Referer": "http://127.0.0.1:9999/page", "Cookie": "sid=secret123"},
                })
                tid = created["id"]
                persisted = svc.store.get(tid)
                self.assertIsNotNone(persisted)
                assert persisted is not None
                self.assertEqual(persisted.request_headers.get("Referer"), "http://127.0.0.1:9999/page")
                self.assertNotIn("Cookie", persisted.request_headers)
                eph = getattr(svc, "_ephemeral_task_headers", {})
                self.assertEqual(eph.get(tid, {}).get("Cookie"), "sid=secret123")
            finally:
                svc.close()

    def test_cluster2_loopback_redirect_allowed_only_from_loopback(self) -> None:
        self.assertIsNotNone(_safe_url("http://127.0.0.1:8080/dl", "http://127.0.0.1:8080/api"))
        # External -> loopback SSRF must remain blocked!
        self.assertIsNone(_safe_url("http://127.0.0.1:8080/dl", "https://evil.example/api"))
        self.assertIsNone(_safe_url("http://10.0.0.1/internal", "http://127.0.0.1:8080/api"))

    def test_cluster3_likely_does_not_star_old_version_or_source_over_release(self) -> None:
        old = MatrixElement(id="1", tag="a", text="App 4.7 (Old Version)", target_url="http://ex.test/app-4.7.exe",
                            host="ex.test", score=15, category="secondary", is_chrome=True, file_kind="applications",
                            payload_role="page_media")
        curr = MatrixElement(id="2", tag="a", text="Download App v4.8 (64-bit)", target_url="http://ex.test/dl",
                             host="ex.test", score=100, category="high_utility", is_chrome=False)
        starred = star_likely([old, curr], "http://ex.test/app", ask=lambda _: {"clear": True, "first": 0, "lead": 0.9, "is_file": True})
        self.assertFalse(starred)

        src = MatrixElement(id="3", tag="a", text="Download Source (tar.gz)", target_url="http://ex.test/archive/main.tar.gz",
                            host="ex.test", score=100, category="high_utility", file_kind="archives", payload_role="page_media")
        bin_rel = MatrixElement(id="4", tag="a", text="App v3.2 (Win64).zip", target_url="http://ex.test/app-win64.zip",
                                host="ex.test", score=100, category="high_utility", file_kind="archives", payload_role="core_payload")
        starred2 = star_likely([src, bin_rel], "http://ex.test/releases", ask=lambda _: {"clear": True, "first": 0, "lead": 0.9, "is_file": True})
        self.assertFalse(starred2)

    def test_cluster4_loopback_host_capability_scoped_by_port(self) -> None:
        cache = HostCapabilityCache()
        cache.remember("http://127.0.0.1:10001/a", preferred_engine="clearcote", requires_headless=True)
        self.assertIsNotNone(cache.get("http://127.0.0.1:10001/b"))
        self.assertIsNone(cache.get("http://127.0.0.1:10002/b"))

    def test_wave3_http_410_capped_to_one_fresh_attempt_when_zero_bytes(self) -> None:
        self.assertEqual(attempts_for(410, 4, 0), 1)
        self.assertEqual(attempts_for(410, 4, 1024), 4)

    def test_wave3_dead_and_deprecated_links_demoted_when_live_download_exists(self) -> None:
        from engine.element_scorer import ElementScorer
        dead = MatrixElement(id="d", tag="a", text="Pack v1.5.zip (Single File — Dead Link)",
                             target_url="http://ex.test/dead/pack.zip", host="ex.test",
                             score=100, category="high_utility", is_best=True)
        dep = MatrixElement(id="o", tag="a", text="Pack Preview v1.2 (Deprecated)",
                            target_url="http://ex.test/old.zip", host="ex.test",
                            score=99, category="high_utility", is_best=False)
        p1 = MatrixElement(id="p1", tag="a", text="Pack_v1.5.zip.001",
                           target_url="http://ex.test/p1.001", host="ex.test",
                           score=72, category="high_utility", is_best=True,
                           is_multipart=True, multipart_base="Pack_v1.5.zip", multipart_part=1)
        p2 = MatrixElement(id="p2", tag="a", text="Pack_v1.5.zip.002",
                           target_url="http://ex.test/out?id=2", host="ex.test",
                           score=10, category="secondary", is_best=True,
                           is_multipart=True, multipart_base="Pack_v1.5.zip", multipart_part=2)
        items = [dead, dep, p1, p2]
        ElementScorer._apply_post_rank_hygiene(items)
        self.assertFalse(dead.is_best)
        self.assertLessEqual(dead.score, 25)
        self.assertLessEqual(dep.score, 25)
        self.assertEqual(p2.category, "high_utility")
        self.assertGreaterEqual(p2.score, 72)
        self.assertIs(items[0], p1)

    def test_gen2_helper_crash_and_body_read_classified_transient(self) -> None:
        for msg in (
            "Rust transfer-core stopped before answering",
            "RETRYABLE:body_read_error: error decoding response body",
            "RETRYABLE:size_mismatch: expected 3145728, got 3145216",
        ):
            self.assertEqual(classify_failure(RuntimeError(msg)), FailureClass.TRANSIENT_NETWORK, msg)

    def test_gen2_prefer_this_system_includes_js_download_buttons(self) -> None:
        from unittest.mock import patch
        from engine.explore_systems import prefer_this_system

        lin = MatrixElement(
            id="l", tag="a", text="Linux x86_64 (.AppImage)",
            target_url="http://ex.test/app-linux.AppImage", host="ex.test",
            score=99, category="high_utility", file_kind="applications",
            payload_role="core_payload",
        )
        mac = MatrixElement(
            id="m", tag="a", text="macOS Universal (.dmg)",
            target_url="http://ex.test/app-macos.dmg", host="ex.test",
            score=99, category="high_utility", file_kind="disk_images",
            payload_role="core_payload",
        )
        win_btn = MatrixElement(
            id="w", tag="button", text="Download Windows x64 (v4.2)",
            target_url="", host="", score=98, category="high_utility",
        )
        items = [lin, mac, win_btn]
        with patch("engine.explore_systems.this_computer", return_value=("windows", "x64")):
            moved = prefer_this_system(items)
        self.assertTrue(moved)
        self.assertGreater(win_btn.score, lin.score)
        self.assertGreater(win_btn.score, mac.score)

    def test_gen2_extract_revealed_multipart_links_contiguous(self) -> None:
        from engine.button_follower import _extract_revealed_multipart_links

        cands = [
            {"tag": "a", "visible": True, "behind": False, "disabled": False,
             "text": "Download Part 2", "href": "http://ex.test/dl/part/2?tok=abc"},
            {"tag": "a", "visible": True, "behind": False, "disabled": False,
             "text": "Download Part 1", "href": "http://ex.test/dl/part/1?tok=abc"},
            {"tag": "a", "visible": True, "behind": False, "disabled": False,
             "text": "Download Part 3", "href": "http://ex.test/dl/part/3?tok=abc"},
        ]
        got = _extract_revealed_multipart_links(cands, cands[1])
        self.assertEqual(got, [
            "http://ex.test/dl/part/1?tok=abc",
            "http://ex.test/dl/part/2?tok=abc",
            "http://ex.test/dl/part/3?tok=abc",
        ])

    def test_gen2_merge_live_elements_preserves_shadow_buttons_and_form_inputs(self) -> None:
        from engine.dom_cleaner import DomCleaner
        from engine.live_dom_extractor import merge_live_elements

        cleaner = DomCleaner(base_url="http://ex.test/page")
        added = merge_live_elements(
            cleaner,
            [
                {
                    "kind": "button",
                    "url": "http://cdn.test/mirror/dispatch",
                    "method": "POST",
                    "form_data": {"dataset": "borealis", "slot": "abc123"},
                    "text": "Download Dataset Archive",
                    "id": "start-dl",
                    "classes": ["btn"],
                    "in_frame": True,
                }
            ],
            [],
            "http://ex.test/page",
        )
        self.assertEqual(added, 1)
        el = cleaner.elements[0]
        self.assertEqual(el.tag, "button")
        self.assertEqual(el.method, "POST")
        self.assertEqual(el.form_inputs, {"dataset": "borealis", "slot": "abc123"})
        self.assertEqual(el.target_url, "http://cdn.test/mirror/dispatch")


if __name__ == "__main__":
    unittest.main()

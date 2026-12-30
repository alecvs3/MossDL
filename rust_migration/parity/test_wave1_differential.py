"""Python half of the Wave 1 cross-language differential parity oracle.

Verifies Python (`engine/`) matches every case in `src-tauri/crates/control-plane/tests/cases/wave1_parity_cases.json`,
which `crates/control-plane/tests/wave1_parity.rs` verifies simultaneously in Rust.
"""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from engine.content_disposition import filename_from_disposition
from engine.download_key import download_key
from engine.failure_reasons import failure_reason
from engine.file_sniff import suffix_from_head
from engine.host_refusal import refusal
from engine.protocols import resolve_protocol
from engine.url_cleanup import strip_tracking_params

CASES = json.loads((Path(__file__).resolve().parents[2] / "src-tauri/crates/control-plane/tests/cases/wave1_parity_cases.json").read_text(encoding="utf-8"))


class Wave1PythonRustParityTests(unittest.TestCase):
    def test_url_cleanup(self) -> None:
        for case in CASES["url_cleanup"]:
            self.assertEqual(strip_tracking_params(case["input"]), case["expected"])

    def test_content_disposition(self) -> None:
        for case in CASES["content_disposition"]:
            self.assertEqual(filename_from_disposition(case["input"]), case["expected"])

    def test_file_sniff(self) -> None:
        for case in CASES["file_sniff"]:
            self.assertEqual(suffix_from_head(bytes.fromhex(case["hex"])), case["expected"])

    def test_download_key_pairs(self) -> None:
        for a, b in CASES["download_key_same_pairs"]:
            self.assertEqual(download_key(a), download_key(b))
        for a, b in CASES["download_key_diff_pairs"]:
            self.assertNotEqual(download_key(a), download_key(b))

    def test_failure_reasons(self) -> None:
        for case in CASES["failure_reasons"]:
            self.assertEqual(failure_reason(case["error"], case["status"]), case["expected"])

    def test_host_refusal(self) -> None:
        for case in CASES["host_refusal"]:
            self.assertEqual(refusal(case["input"]), case["expected"])

    def test_protocols(self) -> None:
        for case in CASES["protocols"]:
            items = resolve_protocol(case["url"])
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0].provider, case["expected_provider"])
            self.assertEqual(items[0].direct_url, case["expected_direct"])


if __name__ == "__main__":
    unittest.main()

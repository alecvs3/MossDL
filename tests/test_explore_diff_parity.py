"""Tests for the Wave 7 full-row Explore differential parity harness and HTML rule fixtures."""
from __future__ import annotations

import unittest

from scripts import explore_diff_parity as parity


class ExploreDiffParityTests(unittest.TestCase):
    def test_all_local_html_fixtures_trigger_intended_rules_and_gates(self) -> None:
        cases = parity.load_fixture_cases()
        self.assertGreaterEqual(len(cases), 13)
        for case in cases:
            out = parity.eval_python(case)
            errs = parity.check_fixture_expectations(case, out)
            self.assertEqual(errs, [], f"fixture {case['id']} failed expectations: {errs}")
            self.assertEqual(parity.diff_outputs(out, out), [])

    def test_diff_outputs_catches_single_field_mutation(self) -> None:
        case = parity.load_fixture_cases()[0]
        py_out = parity.eval_python(case)
        rs_out = {
            **py_out,
            "rows": [dict(r) for r in py_out["rows"]],
        }
        self.assertTrue(rs_out["rows"])
        rs_out["rows"][0]["score"] += 1
        diffs = parity.diff_outputs(py_out, rs_out)
        self.assertTrue(any(".score]" in d for d in diffs), f"expected score diff, got {diffs}")

        rs_gate = {**py_out, "gate_type": "login_gate"}
        gate_diffs = parity.diff_outputs(py_out, rs_gate)
        self.assertTrue(any("[gate_type]" in d for d in gate_diffs), f"expected gate diff, got {gate_diffs}")


if __name__ == "__main__":
    unittest.main()

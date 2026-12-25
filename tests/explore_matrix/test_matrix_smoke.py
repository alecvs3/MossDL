"""Fast checks: generator coverage, judging rules, and a few browser-free cases."""
from __future__ import annotations

import itertools
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from engine.rust_session import find_transfer_core  # noqa: E402
from tests.explore_matrix import conditions, judge  # noqa: E402
from tests.explore_matrix.files import WANTED, build_manifest  # noqa: E402
from tests.explore_matrix.run import run_one  # noqa: E402


class GeneratorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dims = conditions.suite_dims("baseline")
        cls.cases, cls.dropped, cls.universe = conditions.generate()
        cls.valid, _ = conditions.valid_universe(cls.dims)

    def test_every_possible_pair_is_covered(self):
        for a, b in itertools.combinations(self.dims, 2):
            possible = {(c[a], c[b]) for c in self.valid}
            covered = {(c[a], c[b]) for c in self.cases}
            self.assertEqual(possible - covered, set(), f"{a} x {b}")

    def test_every_gate_plugin_connection_is_covered(self):
        key = lambda c: (c["gate"], c["plugin"], c["connection"])
        self.assertEqual({key(c) for c in self.valid}, {key(c) for c in self.cases})

    def test_cases_are_possible_and_reproducible(self):
        self.assertEqual([conditions.violations(c) for c in self.cases], [[]] * len(self.cases))
        self.assertEqual(self.cases, conditions.generate()[0])
        self.assertEqual(sum(self.dropped.values()) + len(self.valid), self.universe)
        self.assertTrue(all(c[d] in self.dims[d] for c in self.cases for d in self.dims))


class RequestSuiteTests(unittest.TestCase):
    def test_pairs_and_clear_request_triples_are_covered(self):
        dims = conditions.suite_dims("request")
        cases, _, _ = conditions.generate(suite="request")
        valid, _ = conditions.valid_universe(dims)
        for a, b in itertools.combinations(dims, 2):
            self.assertEqual({(c[a], c[b]) for c in valid} - {(c[a], c[b]) for c in cases}, set(), f"{a} x {b}")
        triples = lambda rows: {(c["gate"], c["plugin"], c["connection"]) for c in rows
                                if c["request"] == "clear" and c["model"] == "simple"}
        self.assertEqual(triples(valid), triples(cases))


class JudgeTests(unittest.TestCase):
    CASE = {"gate": "none", "plugin": "none", "signin": "none", "autosolve": "off", "browser": "none",
            "page": "single"}

    def test_wrong_bytes_never_pass_even_under_the_right_name(self):
        manifest = build_manifest(1)
        with tempfile.TemporaryDirectory() as folder:
            (Path(folder) / WANTED).write_bytes(b"<html>not the file</html>")
            files = judge.saved_files(Path(folder), manifest)
        outcome, _ = judge.judge(self.CASE, None, {"state": "completed"}, files)
        self.assertEqual(outcome, "wrong_file")
        self.assertNotIn(outcome, judge.PASSING)

    def test_completed_without_a_file_is_wrong(self):
        self.assertEqual(judge.judge(self.CASE, None, {"state": "completed"}, [])[0], "wrong_file")


@unittest.skipIf(find_transfer_core() is None, "transfer-core is needed")
class LiveCaseTests(unittest.TestCase):
    def _run(self, page="single", gate="none", connection="direct", plugin="none", signin="none"):
        case = {"page": page, "gate": gate, "connection": connection, "browser": "none", "model": "today",
                "request": "blank", "plugin": plugin, "autosolve": "off", "signin": signin}
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            result = run_one(case, conditions.SEED, Path(tmp))
        self.assertEqual(result.get("blocked_connects"), [], result)
        return result

    def test_direct_download(self):
        result = self._run()
        self.assertEqual(result["outcome"], "right_file", result)

    def test_socks5_route_carries_every_request(self):
        result = self._run(connection="socks5")
        self.assertEqual(result["outcome"], "right_file", result)
        self.assertGreaterEqual(result["proxy_seen"], 1)

    def test_working_plugin_over_http_proxy(self):
        result = self._run(connection="http_proxy", plugin="works")
        self.assertEqual(result["outcome"], "right_file", result)
        self.assertGreaterEqual(result["plugin_api_hits"], 1)

    def test_login_gate_is_reported_without_a_saved_sign_in(self):
        result = self._run(gate="login")
        self.assertEqual((result["outcome"], result["gate_reported"]), ("stopped_correctly", "login_gate"), result)


if __name__ == "__main__":
    unittest.main()

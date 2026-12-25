"""A branch outcome alone can never certify completion of a site."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmark.explore_corpus.v5_completion import DELIVERY, GATE, OPEN, RESPONSE, decide, reconcile


class CompletionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ledger = dict(goal="release.zip", branches=[dict(route="main", evidence="Account required")])
        self.approval = dict(decision=GATE, goal="release.zip", reviewer="independent", reason="Login wall",
                             all_routes_checked=True, gates=[dict(route="main", shard_sha256="a",
                                                                 kind="login", evidence="Account required")])
        self.terminal = dict(status="login_gate", terminal_links=[])
        self.captures = {"a": dict(record_id="record", terminal=self.terminal)}

    def status(self):
        return decide(self.root, self.ledger, self.approval, self.captures)[0]

    def test_only_reviewed_unavoidable_gates_close(self):
        self.assertEqual(self.status(), GATE)
        self.approval["all_routes_checked"] = False
        self.assertEqual(self.status(), OPEN)
        self.approval["all_routes_checked"] = True
        self.ledger["branches"].append(dict(route="alternate", evidence="Pending"))
        self.assertEqual(self.status(), OPEN)

    def test_unresolved_routes_and_stale_review_stay_open(self):
        for outcome in ("error", "captcha_gate", "dead_or_empty", "budget_exhausted",
                        "provider_handoff", "observed_download", "verified_download"):
            self.terminal["status"] = outcome
            self.assertEqual(self.status(), OPEN, outcome)
        self.terminal["status"] = "login_gate"
        self.captures["new"] = self.captures["a"]
        self.assertEqual(self.status(), OPEN)
        self.approval.clear()
        self.assertEqual(self.status(), OPEN)

    def test_verification_is_bound_to_exact_bytes_and_goal(self):
        digest = "a" * 64
        self.approval.update(decision=DELIVERY, proof="proof.json", shard_sha256="a", record_id="record")
        proof = dict(goal="release.zip", source="publisher", expected_size=42, measured_size=42,
                     expected_sha256=digest, measured_sha256=digest, record_id="record")
        (self.root / "proof.json").write_text(json.dumps(proof))
        link = dict(filename="release.zip", sha256=digest, verified=True, size_bytes=42)
        self.terminal.update(status="verified_download", terminal_links=[link])
        self.assertEqual(self.status(), DELIVERY)
        for field, wrong in (("sha256", "b"*64), ("verified", False), ("size_bytes", 5), ("filename", "other")):
            previous = link[field]
            link[field] = wrong
            self.assertEqual(self.status(), OPEN)
            link[field] = previous
        self.ledger["parts"] = ["release.zip", "part2.zip"]
        self.assertEqual(self.status(), OPEN)
        del self.ledger["parts"]
        self.approval["shard_sha256"] = "changed"
        self.assertEqual(self.status(), OPEN)

    @patch("benchmark.explore_corpus.v5_completion.validate_record", return_value=[])
    def test_replays_are_not_distinct_decisions_or_false_downloads(self, validate):
        (self.root / "manifest.json").write_text(json.dumps({"assignments": {"01": ["a"]}}))
        record = dict(site_id="a", record_id="same", terminal=dict(
            status="observed_download", terminal_links=[dict(url_redacted="https://api.hcaptcha.com/check")]))
        for i in range(2):
            (self.root / f"{i}.jsonl").write_text(json.dumps(dict(record, elapsed_ms=i)))
        report = reconcile(self.root)
        self.assertEqual((report["attempts"], report["distinct_records"]), (2, 1))
        self.assertEqual(report["sites"]["a"]["outcomes"], {"quarantined_verification_traffic": 2})
        self.assertEqual(report["counts"][OPEN], 1)

    def test_response_tier_needs_bound_click_identity_size_and_network(self):
        self.approval.update(decision=RESPONSE, filename="release.zip", size_bytes=42,
                             shard_sha256="a", record_id="record")
        link = dict(filename="release.zip", size_bytes=42, content_type="application/zip",
                    url_redacted="https://files.test/file")
        self.terminal.update(status="observed_download", terminal_links=[link])
        event = dict(kind="file", status=200, attachment=True)
        self.captures["a"]["hops"] = [dict(action="click", chosen_index=0, network_v1=[event])]
        self.assertEqual(self.status(), RESPONSE)
        for key, value in (("filename", None), ("size_bytes", None), ("content_type", "text/html"),
                           ("url_redacted", "https://api.hcaptcha.com/check")):
            old = link[key]
            link[key] = value
            self.assertEqual(self.status(), OPEN)
            link[key] = old
        event["status"] = 403
        self.assertEqual(self.status(), OPEN)
        event["kind"] = "download"
        self.assertEqual(self.status(), RESPONSE)
        self.approval["goal"] = "other.zip"
        self.assertEqual(self.status(), OPEN)

    def test_manifest_keeps_missing_sites_in_denominator(self):
        (self.root / "manifest.json").write_text(json.dumps({"assignments": {"01": ["a", "b"]}}))
        report = reconcile(self.root)
        self.assertEqual(report["assigned"], 2)
        self.assertEqual(report["counts"][OPEN], 2)
        self.assertEqual(report["pending"], {"pin_or_capture": ["a", "b"]})

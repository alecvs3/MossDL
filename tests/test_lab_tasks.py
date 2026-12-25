"""Model-input boundary and artifact verification on local data only."""
import io
import json
import tempfile
import unittest
import zipfile
from itertools import product
from pathlib import Path

from benchmark.explore_corpus.lab import tasks


class LabTaskTests(unittest.TestCase):
    def test_payload_is_stable_unique_and_inert(self):
        choices = product(("2.0", "2.1"), ("Windows", "Linux"),
                          ("x64", "arm64"), ("installer", "portable"))
        seen = set()
        for args in choices:
            data = tasks.payload(*args)
            self.assertEqual(data, tasks.payload(*args))
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                self.assertEqual(archive.namelist(), ["release.txt"])
                self.assertEqual(archive.read("release.txt").decode(), "SampleApp " + " ".join(args) + "\n")
            seen.add(data)
        self.assertEqual(len(seen), 16)

    def test_pinned_answers_and_isolated_goals(self):
        pairs = tasks.cases()
        self.assertEqual(len(pairs), 6)
        for goal, reference in pairs[:4]:
            self.assertEqual(set(goal), {"id", "version", "platform", "arch", "format"})
            data = tasks.payload(goal["version"], goal["platform"], goal["arch"], goal["format"])
            verdict = tasks.verify(reference, "download", [data])
            self.assertTrue(verdict["correct"])
            self.assertEqual(verdict["reason"], "verified")
        self.assertEqual(pairs[4][0]["arch"], None)
        self.assertEqual(pairs[5][0]["arch"], "riscv64")
        for (_, ref), expected in zip(pairs[4:], ("clarify", "defer"), strict=True):
            self.assertTrue(tasks.verify(ref, expected, [])["correct"])
            self.assertFalse(tasks.verify(ref, expected, [b"extra"])["correct"])
            self.assertFalse(tasks.verify(ref, "download", [])["correct"])

    def test_extra_missing_duplicate_and_wrong_version(self):
        first, second = [ref for _, ref in tasks.cases()[:2]]
        both = {"decision": "download", "sha256": first["sha256"] + second["sha256"]}
        a = tasks.payload("2.1", "Windows", "x64", "portable")
        b = tasks.payload("2.1", "Windows", "arm64", "portable")
        wrong = tasks.payload("1.9", "Windows", "x64", "portable")
        for delivery, reason in (([a], "missing"), ([a, a], "duplicate"),
                                 ([a, b, wrong], "extra"), ([a, wrong], "wrong_identity")):
            verdict = tasks.verify(both, "download", delivery)
            self.assertFalse(verdict["correct"])
            self.assertEqual(verdict["reason"], reason)
        self.assertTrue(tasks.verify(both, "download", [b, a])["correct"])
        self.assertEqual(tasks.verify(first, "defer", [])["reason"], "wrong_decision")

    def test_malformed_keys_cannot_award_success(self):
        for digests in ([], ["bogus"], ["a" * 64] * 2):
            with self.assertRaises(ValueError):
                tasks.verify({"decision": "download", "sha256": digests}, "download", [])

    def test_starter_answer_key_is_excluded_from_requests(self):
        original = tasks.starter_cases()
        self.assertEqual(len(original), 4)
        for goal, ref in original:
            self.assertEqual(set(goal), {"id", "request"})
            self.assertFalse(tasks.verify(ref, "download", [])["correct"])
        self.assertTrue(tasks.verify(original[-1][1], "clarify", [])["correct"])
        path = Path(tasks.__file__).with_name("starter_cases.json")
        record = json.loads(path.read_text(encoding="utf-8-sig"))
        record["verifier_only"]["assets"][0]["sha256"] = "b" * 64
        with tempfile.TemporaryDirectory() as td:
            altered = Path(td) / "changed.json"
            altered.write_text(json.dumps(record), encoding="utf-8")
            updated = tasks.starter_cases(altered)
        self.assertNotEqual(original[0][1], updated[0][1])
        self.assertEqual(json.dumps([g for g, _ in original]), json.dumps([g for g, _ in updated]))

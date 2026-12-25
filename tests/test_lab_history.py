"""Offline checks for minimized, append-only fixture observations."""
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from benchmark.explore_corpus.lab.history import History


class HistoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "lab" / "trajectories.sqlite"
        self.history = History(self.path)
        self.key = self.history.start("run1", "sample-01", "dynamic", "baseline", "clearcote", 0)
        self.controls = [
            {"id": "private01", "text": "2.1", "disabled": False},
            {"id": "private02", "text": "2.0 private03", "bbox": {"x": 17, "width": 99},
             "href": "private04", "score": 0.23, "newly_appeared": True, "became_enabled": False},
        ]

    def click(self, seq=0):
        self.history.step(self.key, seq, "release", self.controls, "private02", "click", 1.5)

    def test_read_durable_before_action_and_after_failure(self):
        self.click()
        pending = History(self.path).replay(self.key)
        step = pending["steps"][0]
        self.assertIsNone(step["result"])
        self.assertEqual(step["chosen_index"], 1)
        first, second = step["candidates"]
        self.assertEqual(second["version"], "2.0")
        self.assertIsNone(first["visible"])
        self.assertFalse(first["disabled"])
        self.assertEqual(second["bbox"]["width"], 96)
        self.assertEqual(second["score"], 0.23)
        self.assertTrue(second["newly_appeared"])
        self.assertFalse(second["became_enabled"])
        self.history.finish(self.key, "error", {"correct": False, "reason": "interrupted"})
        self.assertEqual(step, self.history.replay(self.key)["steps"][0])
        self.assertNotIn(b"private", self.path.read_bytes())

    def test_reject_out_of_order_and_duplicate_events(self):
        with self.assertRaises(ValueError):
            self.click(1)
        with self.assertRaises(ValueError):
            self.history.transition(self.key, 0, "changed", 0)
        self.click()
        with self.assertRaises(ValueError):
            self.click(1)
        with self.assertRaises(ValueError):
            self.history.transition(self.key, 0, "download", 10)
        self.history.transition(self.key, 0, "changed", 10)
        with self.assertRaises(ValueError):
            self.history.transition(self.key, 0, "changed", 10)
        verdict = {"correct": True, "reason": "clarified"}
        with self.assertRaises(ValueError):
            self.history.finish(self.key, "clarify", verdict)
        self.history.step(self.key, 1, "platform", [], None, "clarify", 2)
        self.history.transition(self.key, 1, "clarify", 4)
        self.history.finish(self.key, "clarify", verdict)
        out = self.history.replay(self.key)
        self.assertTrue(out["correct"])
        self.assertEqual([s["result"] for s in out["steps"]], ["changed", "clarify"])
        with self.assertRaises(ValueError):
            self.history.finish(self.key, "clarify", verdict)
        with self.assertRaises(ValueError):
            self.click(2)

    def test_unknown_choices_do_not_commit(self):
        for options in ([], self.controls * 2):
            with self.assertRaises(ValueError):
                self.history.step(self.key, 0, "release", options, "private02", "click", 1)
        self.assertEqual(self.history.replay(self.key)["steps"], [])

    def test_concurrent_writers_cannot_overwrite_pending_decision(self):
        def attempt(_):
            try:
                self.click()
                return True
            except ValueError:
                return False
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(attempt, range(4))), 1)

    def test_download_verifier_evidence_separate_from_observations(self):
        self.history.step(self.key, 0, "static", [
            {"id": "file", "text": "1.9 Windows x64 portable Archive"}
        ], "file", "download", 1)
        self.history.transition(self.key, 0, "download", 2)
        self.history.finish(self.key, "download", {
            "correct": False, "reason": "wrong_identity",
            "evidence": {"sha256": ["b"*64], "path": "private"}
        })
        out = self.history.replay(self.key)
        self.assertEqual(out["evidence"]["count"], 1)
        self.assertNotIn("private", json.dumps(out))
        self.assertNotIn("b"*64, json.dumps(out["steps"]))
        self.assertEqual(out["steps"][0]["candidates"][0]["version"], "1.9")

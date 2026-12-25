"""End-to-end Clearcote checks use only the closed loopback lab."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from benchmark.explore_corpus.lab import run
from benchmark.explore_corpus.lab.browser import collect
from benchmark.explore_corpus.lab.fixture import serve
from benchmark.explore_corpus.lab.history import History
from benchmark.explore_corpus.lab.tasks import cases, verify


class WorkflowTests(unittest.TestCase):
    def test_direct_resolver_against_pinned_references(self):
        with serve(44) as origin:
            for goal, ref in cases():
                decision, files = run.direct(origin, goal)
                self.assertTrue(verify(ref, decision, files)["correct"])

    def test_reject_nonlocal_input_before_launch(self):
        with self.assertRaises(ValueError):
            collect(None, "https://example.org", "dynamic", "goal", {}, None, "invalid")
        with self.assertRaises(ValueError):
            run.direct("http://127.0.0.1:20.example.org", cases()[0][0])

    def test_error_persists_before_propagation(self):
        with tempfile.TemporaryDirectory() as folder:
            h = History(Path(folder) / "lab.sqlite")
            ids = []
            def fail(*args):
                ids.append(args[-1])
                raise RuntimeError("browser unavailable")
            with patch.object(run, "collect", side_effect=fail), self.assertRaises(RuntimeError):
                run.trial(None, "unused", h, "run", 42, "static", "blind", *cases()[0])
            self.assertEqual(h.replay(ids[0])["decision"], "error")

    @unittest.skipUnless(os.environ.get("MOSSDL_TEST_CLEARCOTE_LAB") == "1", "opt-in installed Clearcote")
    def test_actual_browser_and_replay(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            output, summary = run.experiment(root, seed=24, repeats=1)
            self.assertEqual(summary["browser"]["dynamic/goal"]["outcomes"],
                             {"clarified": 1, "deferred": 1, "verified": 4})
            self.assertEqual(summary["browser"]["static/goal"]["correct"], 6)
            self.assertEqual(sum(summary["paired"].values()), 12)
            report = json.loads((output / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(len(report["attempts"]), 24)
            self.assertTrue((output / "summary.md").is_file())
            h = History(root / "trajectories.sqlite")
            a = next(x for x in report["attempts"] if x["layout"] == "dynamic" and
                     x["policy"] == "goal" and x["task_id"] == "sample-01")
            replay = h.replay(a["attempt_id"])
            self.assertEqual([s["result"] for s in replay["steps"]], ["changed"] * 3 + ["download"])
            self.assertEqual(replay["evidence"]["sha256"], cases()[0][1]["sha256"])
            rows = [json.loads(line) for line in (output / "decisions.jsonl").read_text().splitlines()]
            self.assertEqual(len(rows), summary["decisions"])
            self.assertTrue(all("sha256" not in json.dumps(row["inputs"]) for row in rows))
            sample = [r for r in rows if r["lineage"]["attempt_id"] == a["attempt_id"]]
            self.assertEqual([len(r["targets"]["valid_indices"]) for r in sample], [1, 1, 1, 2])
            self.assertEqual([len(r["inputs"]["history"]) for r in sample], [0, 1, 2, 3])
            self.assertTrue(all(r["targets"]["selected_valid"] for r in sample))

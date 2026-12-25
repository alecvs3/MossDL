"""Offline reviewed-pair admission and context tests."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from benchmark.explore_corpus import train_ranker as trainer
from benchmark.explore_corpus.coverage import coverage


class ReviewedTrainingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.snapshot = self.folder / "sample.explore.json"
        self.review = self.folder / "sample.review.json"
        self.data = {
            "site_id": "fixture-training-01", "split": "train",
            "domain": "fixture-training.test", "url": "https://fixture-training.test/",
            "expected_terminal_host": "expected.test",
            "elements": [
                {"id": str(i), "score": i, "method": "POST", "host": "expected.test"}
                for i in range(82)
            ],
        }
        self.snapshot.write_text(json.dumps(self.data), encoding="utf-8")

    def write_review(self, **overrides):
        with contextlib.redirect_stdout(io.StringIO()):
            trainer.main(["--snapshots-dir", str(self.folder), "--review-template", self.snapshot.name])
        review = json.loads(self.review.read_text(encoding="utf-8"))
        review.update(reviewer="local", task_id="fixture-task", positive_indices=[81], negative_indices=[0])
        review.update(overrides)
        self.review.write_text(json.dumps(review), encoding="utf-8")

    def test_blank_template_does_not_block_other_reviews(self):
        trainer._create_review_template(self.snapshot, trainer.audit_snapshots(self.folder))
        self.assertEqual(coverage(self.folder)["reviewed_pages"], 0)
        self.assertEqual(trainer._load_real_train_snapshots(self.folder), [])

    def test_caps_distinguish_unknown_from_verified_miss(self):
        self.assertIsNone(coverage(self.folder)["caps"]["80"]["known_hit_rate"])
        self.write_review(positive_indices=[22, 81])
        report = coverage(self.folder)
        self.assertEqual(report["pages_with_known_positive"], 1)
        self.assertEqual(report["caps"]["20"]["known_hit_rate"], 0)
        self.assertEqual(report["caps"]["80"]["known_hit_rate"], 1)
        self.assertEqual(report["caps"]["80"]["known_positive_recall"], 0.5)
        self.assertEqual(report["caps"]["all"]["known_positive_recall"], 1)

    def test_unreviewed_is_excluded_even_with_host_and_post(self):
        self.assertEqual(trainer._load_real_train_snapshots(self.folder), [])

    def test_late_pair_uses_full_features_but_only_reviewed_gradients(self):
        self.write_review()
        [(ctx, candidates, labels)] = trainer._load_real_train_snapshots(self.folder)
        self.assertFalse(candidates[0].is_known_hoster)
        self.assertEqual(labels, [0] + [None] * 80 + [1])
        expected = trainer.extract_page_features(candidates, ctx)
        with patch.object(trainer, "_fit_tree", wraps=trainer._fit_tree) as fit:
            model = trainer.train_model([], n_trees=1, snapshots_dir=self.folder)
        rows = fit.call_args.args[0]
        self.assertEqual(rows[:2], [expected[0], expected[81]])
        self.assertEqual(len(rows), 42)  # 2 reviewed + 20 synthetic pairs
        counts = model["training"]["counts"]
        self.assertEqual(counts["context_only_rows"], 80)
        self.assertEqual(counts["reviewed_rows"], 2)
        self.assertEqual(counts["reviewed_groups"], 1)

    def test_stale_and_conflicting_reviews_are_rejected(self):
        self.write_review()
        for indices in ([81], [0, 0], [-1], [82], [False]):
            with self.subTest(indices=indices):
                review = json.loads(self.review.read_text(encoding="utf-8"))
                review["negative_indices"] = indices
                self.review.write_text(json.dumps(review), encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "review index"):
                    trainer._load_real_train_snapshots(self.folder)
        self.snapshot.write_text(json.dumps(self.data, indent=2), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "stale"):
            trainer._load_real_train_snapshots(self.folder)

    def test_one_sided_review_has_no_invented_pair(self):
        self.write_review(negative_indices=[])
        self.assertEqual(trainer._load_real_train_snapshots(self.folder), [])

    def test_conflict_quarantines_reviewed_snapshot(self):
        self.write_review()
        other = dict(self.data, site_id="other-id", split="val")
        (self.folder / "other.explore.json").write_text(json.dumps(other), encoding="utf-8")
        self.assertEqual(trainer._load_real_train_snapshots(self.folder), [])

    def test_cli_refuses_synthetic_only_export(self):
        out = self.folder / "candidate.json"
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as exc:
                trainer.main(["--snapshots-dir", str(self.folder), "--trees", "1", "--out", str(out)])
        self.assertEqual(exc.exception.code, 2)
        self.assertFalse(out.exists())

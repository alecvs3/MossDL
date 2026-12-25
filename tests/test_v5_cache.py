"""Offline collection and reviewed V5 feature cache invariants."""
import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from benchmark.explore_corpus import v5_dataset as dataset
from benchmark.explore_corpus.split_audit import SplitAudit
from tests.test_v5_dataset import _sample_record


class CaptureTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "capture.jsonl"
        self.record = _sample_record()

    def test_checkpoint_and_exclusive_output(self):
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            with dataset.CaptureShard(self.path) as shard:
                shard.append(self.record)
                self.assertEqual(dataset.read_jsonl(self.path), [self.record])
                shard.append(self.record)
        with self.assertRaises(FileExistsError):
            with dataset.CaptureShard(self.path):
                self.fail("Existing output must be preserved")
        self.assertEqual(dataset.read_jsonl(self.path), [self.record])

    def test_single_audit_per_operation(self):
        records = [self.record, _sample_record(site_id="new_site")]
        with patch.object(dataset, "audit_snapshots", return_value=SplitAudit()) as audit:
            dataset.write_jsonl(self.path, records, train_only=True)
            audit.assert_called_once()
            audit.reset_mock()
            self.assertEqual(dataset.read_jsonl(self.path, train_only=True), records)
            audit.assert_called_once()

    @unittest.skipUnless(importlib.util.find_spec("numpy"), "optional offline NumPy cache")
    def test_review_binding_and_split_refresh(self):
        import numpy as np
        from benchmark.explore_corpus.v5_cache import load_shard

        dataset.write_jsonl(self.path, [self.record])
        cold = load_shard(self.path, self.root)
        warm = load_shard(self.path, self.root)
        self.assertFalse(cold.cache_hit)
        self.assertTrue(warm.cache_hit)
        expected = [row for h in self.record["hops"] for row in dataset.extract_context_features(h)]
        np.testing.assert_array_equal(warm.features, np.asarray(expected, dtype=np.float32))
        self.assertEqual(list(warm.reviewed({})), [])
        digest = warm.groups[1]["snapshot_sha256"]
        review = dict(snapshot_sha256=digest, reviewer="fixture", task_id="goal",
                      positive_indices=[0], negative_indices=[2])
        [(group, x, y)] = warm.reviewed({digest: review})
        self.assertEqual(group["hop_index"], 1)
        self.assertEqual(x.shape, (2, 50))
        self.assertEqual(y.tolist(), [1, 0])
        with self.assertRaisesRegex(ValueError, "stale"):
            list(warm.reviewed({digest: dict(review, snapshot_sha256="wrong")}))
        with self.assertRaisesRegex(ValueError, "held-out"):
            load_shard(self.path, self.root, audit=SplitAudit(blocked_roots={"example.org"}))
        self.record["elapsed_ms"] += 1
        dataset.write_jsonl(self.path, [self.record])
        changed = load_shard(self.path, self.root)
        self.assertFalse(changed.cache_hit)
        self.assertEqual(list(changed.reviewed({digest: review})), [])

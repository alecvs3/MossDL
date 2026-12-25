"""Only local synthetic inputs. No network or browser."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from benchmark.explore_corpus import live_runner as live
from benchmark.explore_corpus.loader import CorpusEntry
from benchmark.explore_corpus.recorder import SnapshotRecorder
from scripts.data_factory.judge_queue import export_judge_batch, ingest_verdicts
from scripts.data_factory.store import DataFactoryStore


class CollectionWorkflowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "attempts.sqlite"
        self.entry = CorpusEntry("test-1", "sample.test", "https://sample.test/", "train",
                                 "normal", "official_installer", "direct_file", 1)

    def evaluate(self, response):
        with patch.object(live, "orchestrate_explore", side_effect=[response]):
            return live._evaluate_one_site(self.entry, recorder=live.AttemptLedger(self.path),
                                           plugins=None, plugin_matcher=None, use_browser=False)

    def test_record_empty_error_and_repeated_observations(self):
        first = self.evaluate({"elements": []})
        self.assertTrue(first.snapshot_saved)
        failed = self.evaluate(ValueError("canary"))
        self.assertFalse(failed.snapshot_saved)
        result = {"tier_used": "plugin:test", "elements": [{"target_url": "https://sample.test/canary"}]}
        last = self.evaluate(result)
        self.assertEqual(len({first.attempt_id, failed.attempt_id, last.attempt_id}), 3)
        stats = live.AttemptLedger(self.path).stats()
        self.assertEqual([stats[k] for k in ("finished", "empty", "failed", "open", "candidates")],
                         [2, 1, 1, 0, 1])
        self.assertNotIn(b"canary", self.path.read_bytes())

    def test_persistence_failure_is_visible(self):
        with patch.object(live.AttemptLedger, "finish", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                self.evaluate({"elements": []})
        self.assertEqual(live.AttemptLedger(self.path).stats()["failed"], 1)

    def test_suite_does_not_record_frozen_or_disabled(self):
        from dataclasses import replace
        for split, record in [("train", False), ("frozen_holdout", True)]:
            with patch.object(live, "load_corpus", return_value=[replace(self.entry, split=split)]), \
                 patch.object(live, "orchestrate_explore", return_value={"elements": []}):
                report = live.run_live_suite(splits=[split], record_snapshots=record,
                                             ledger_path=self.path, use_browser=False)
            self.assertFalse(self.path.exists())
            self.assertIsNone(report["outcomes"][0]["attempt_id"])

    def test_legacy_promotion_minimizes_and_deduplicates(self):
        from scripts.data_factory.harvesters import promote_corpus_snapshots
        store = DataFactoryStore(self.root / "legacy")
        SnapshotRecorder(self.root).save_explore_result(
            self.entry, {"elements": [{"form_data": "canary"}] * 201},
        )
        self.assertEqual(promote_corpus_snapshots(store, self.root)["imported"], 1)
        self.assertEqual(promote_corpus_snapshots(store, self.root)["already_imported"], 1)
        db = live.AttemptLedger(store.root / live.DEFAULT_LEDGER_PATH.name)
        self.assertEqual(db.stats()["candidates"], 201)
        self.assertNotIn(b"canary", db.path.read_bytes())
        self.assertEqual(export_judge_batch(store)["count"], 0)

    def test_legacy_fixture_names_are_immutable(self):
        recorder = SnapshotRecorder(self.root)
        first = recorder.save_explore_result(self.entry, {"elements": []})
        second = recorder.save_explore_result(self.entry, {"elements": [{}]})
        self.assertNotEqual(first, second)
        self.assertEqual(json.loads(first.read_text())["elements"], [])

    def test_judge_excludes_transitive_collisions_and_rechecks_ingest(self):
        store = DataFactoryStore(self.root)
        def add(domain, cluster, split):
            bid = store.save_bundle(source_engine="owned", url=f"https://{domain}/",
                                    template_cluster=cluster,
                                    candidates=[{"score": 87, "href": "canary"}] * 90)
            with store._connect() as conn:
                conn.execute("UPDATE bundles SET split=? WHERE bundle_id=?", (split, bid))
            return bid

        add("sealed.test", "group1", "frozen_holdout")
        add("shared.test", "group1", "train")
        add("www2.shared.test", "group2", "train")
        add("linked.test", "group2", "train")
        good = add("other.test", "group3", "train")
        batch = export_judge_batch(store)
        manifest = json.loads(Path(batch["manifest_path"]).read_text())
        self.assertEqual([item["bundle_id"] for item in manifest["items"]], [good])
        item = manifest["items"][0]
        self.assertNotIn("weak_oracle", item)
        self.assertEqual(len(item["candidates"]), 90)
        self.assertNotIn("score", item["candidates"][0])
        self.assertNotIn("canary", json.dumps(item))
        verdict = self.root / "test.json"
        verdict.write_text(json.dumps({"batch_id": batch["batch_id"], "verdicts": [
            {"bundle_id": good, "page_state": "direct_file_page"}]}))
        add("later.test", "group3", "val")
        with self.assertRaisesRegex(ValueError, "Ineligible"):
            ingest_verdicts(store, verdict)

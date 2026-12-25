"""Offline tests for the minimized live corpus attempt ledger."""
import hashlib
import json
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from benchmark.explore_corpus.attempt_ledger import AttemptLedger


class AttemptLedgerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "nested" / "attempts.sqlite"
        self.db = AttemptLedger(self.path)
        self.entry = SimpleNamespace(id="secret-id", split="train", url="https://secret.invalid")
        self.outcome = SimpleNamespace(id=self.entry.id, split="train", status="bucket_c_mechanics",
                                       elapsed_ms=12, detail="secret")

    def test_history_empty_and_failure(self):
        first = self.db.start(self.entry)
        self.assertEqual(AttemptLedger(self.path).stats()["open"], 1)
        second = self.db.start(self.entry)
        self.db.finish(first, self.outcome, [])
        self.db.fail(second, "secret failure")
        self.db.fail(second, "secret failure")
        self.assertEqual(self.db.stats(), dict(legacy=0, attempts=2, open=0, finished=1, failed=1, empty=1, candidates=0))
        self.assertNotIn(b"secret", self.path.read_bytes())

    def test_reject_holdout_and_mismatch(self):
        with self.assertRaises(ValueError):
            self.db.start(SimpleNamespace(split="frozen_holdout"))
        attempt = self.db.start(self.entry)
        self.outcome.split = "val"
        with self.assertRaises(ValueError):
            self.db.finish(attempt, self.outcome, [{}])
        self.assertEqual(self.db.stats()["open"], 1)

    def test_redaction_missingness_and_retry(self):
        attempt = self.db.start(self.entry)
        rows = [{"target_url": "https://secret.invalid/path?token=secret", "method": "secret",
                 "text": "secret", "form_data": {"secret": "secret"}, "visible": False,
                 "bbox": {"x": 13, "width": 63}, "became_enabled": "secret", "tag": "button"}]
        self.db.finish(attempt, self.outcome, rows)
        self.db.finish(attempt, self.outcome, rows)
        with self.assertRaises(ValueError):
            self.db.finish(attempt, self.outcome, [{}])
        with self.assertRaises(ValueError):
            self.db.fail(attempt, "runner_error")
        with closing(sqlite3.connect(self.path)) as db:
            data = json.loads(db.execute("SELECT features_json FROM candidates").fetchone()[0])
        self.assertTrue(data["has_signed_token_params"])
        self.assertIsNone(data["became_enabled"])
        self.assertIsNone(data["is_disabled"])
        self.assertIs(data["is_visible"], False)
        self.assertEqual((data["bbox_width"], data["bbox_left"]), (64, 16))
        self.assertEqual(data["tag"], "button")
        self.assertNotIn(b"secret", self.path.read_bytes())

    def test_atomic_failure(self):
        attempt = self.db.start(self.entry)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("""CREATE TRIGGER simulate_failure BEFORE INSERT ON terminals
                        BEGIN SELECT RAISE(ABORT, 'test'); END""")
            with self.assertRaises(sqlite3.IntegrityError):
                self.db.finish(attempt, self.outcome, [{}])
            self.assertEqual(db.execute("SELECT count(*) FROM candidates").fetchone()[0], 0)
            self.assertEqual(self.db.stats()["open"], 1)

    def test_concurrent_workers(self):
        def record(_):
            attempt = self.db.start(self.entry)
            self.db.finish(attempt, self.outcome, [{}] * 201)
            return attempt

        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = set(pool.map(record, range(12)))
        self.assertEqual(len(ids), 12)
        self.assertEqual(self.db.stats(), dict(legacy=0, attempts=12, open=0, finished=12, failed=0,
                                               empty=0, candidates=12 * 201))

    def test_legacy_import_is_minimized_idempotent_and_audited(self):
        root = self.path.parent
        path = root / "allowed.explore.json"
        source = dict(site_id="secret", domain="allowed.example", url="https://allowed.example/path",
                      split="train", elements=[{"form_data": "secret", "visible": True}])
        path.write_text(json.dumps(source), encoding="utf8")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        for split in ("train", "frozen_holdout"):
            blocked = dict(source, site_id="blocked", domain="blocked.test", url="https://blocked.test", split=split)
            (root / f"{split}.explore.json").write_text(json.dumps(blocked), encoding="utf8")
        self.assertEqual(self.db.import_snapshots(root)["imported"], 1)
        self.assertEqual(self.db.import_snapshots(root)["already_imported"], 1)
        self.assertEqual(self.db.stats(), dict(legacy=1, attempts=1, open=0, finished=0, failed=0, empty=0, candidates=1))
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("""SELECT source_sha256,started_ns,ended_ns,elapsed_ms,state,reason,ingested_ns
                                FROM attempts JOIN terminals USING(attempt_id)""").fetchone()
            self.assertEqual(row[:6], (digest, None, None, None, "legacy", "outcome_unknown"))
            self.assertGreater(row[6], 0)
        self.assertNotIn(b"secret", self.path.read_bytes())
        path.write_text(json.dumps(dict(source, elements=[])), encoding="utf8")
        self.assertEqual(self.db.import_snapshots(root)["imported"], 1)
        self.assertEqual(self.db.stats()["legacy"], 2)

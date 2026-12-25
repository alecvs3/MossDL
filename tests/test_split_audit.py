"""Offline split admission and aggregate-only reporting."""
import hashlib
import json
import sys

import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from benchmark.explore_corpus.split_audit import audit_snapshots, main


def _row(site_id, domain, split="train"):
    return {"id": site_id, "domain": domain, "split": split, "url": f"https://{domain}/private"}


def _catalog(folder, *rows):
    path = folder / "corpus.json"
    path.write_text(json.dumps({"sites": rows}))
    return (path,)


def _snapshot(folder, site_id, domain, split="train", **changes):
    row = _row(site_id, domain, split)
    row["site_id"] = row.pop("id")
    path = folder / f"{site_id}.explore.json"
    path.write_text(json.dumps({**row, "elements": [], **changes}))
    return path


class SplitAuditTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)

    def test_root_and_namespace_conflicts(self):
        tmp_path = self.folder
        catalogs = _catalog(tmp_path, _row("v", "a.example.co.uk", "val"),
                            _row("f", "www.EXAMPLE.org.", "frozen_holdout"))
        _snapshot(tmp_path, "legacy1", "b.example.co.uk")
        _snapshot(tmp_path, "legacy2", "example.org")
        safe = _snapshot(tmp_path, "independent", "other.co.uk")
        result = audit_snapshots(tmp_path, catalogs=catalogs)
        assert result.allowed_paths == {safe}
        assert result.allowed_digests[safe] == hashlib.sha256(safe.read_bytes()).hexdigest()
        assert result.allowed_records[safe]["site_id"] == "independent"
        assert result.validation_conflicts == result.frozen_conflicts == 1
        assert result.summary()["blocked_train_snapshots"] == 2


    def test_id_bridge_and_synthetic_catalog_exclusion(self):
        tmp_path = self.folder
        catalogs = _catalog(tmp_path, _row("bridge", "old.example"),
                            _row("held", "new.example", "val"), _row("catalog", "third.example"))
        _snapshot(tmp_path, "bridge", "new.example")
        _snapshot(tmp_path, "linked", "old.example")
        _snapshot(tmp_path, "snapshot-only", "third.example", "frozen_holdout")
        result = audit_snapshots(tmp_path, catalogs=catalogs)
        assert result.blocked_train_ids == {"bridge", "catalog"}
        assert not result.allowed_paths
        assert result.held_out_snapshots == 1
        assert result.validation_conflicts == 2


    def test_same_split_conflicting_identity_and_invalid_origin(self):
        tmp_path = self.folder
        catalogs = _catalog(tmp_path, _row("reused", "a.example"))
        _snapshot(tmp_path, "reused", "b.example")
        _snapshot(tmp_path, "wrong-origin", "a.example", url="https://nota.example/")
        (tmp_path / "broken.explore.json").write_bytes(b"{")
        result = audit_snapshots(tmp_path, catalogs=catalogs)
        assert result.invalid_snapshots == 2
        assert not result.allowed_paths
        assert result.blocked_train_ids == {"reused"}


    def test_invalid_catalog_cannot_silently_disable_guard(self):
        tmp_path = self.folder
        catalogs = _catalog(tmp_path, _row("train", "valid.example", "typo"))
        with self.assertRaisesRegex(ValueError, "catalog identity"):
            audit_snapshots(tmp_path, catalogs=catalogs)


    def test_cli_reports_counts_only(self):
        tmp_path = self.folder
        _snapshot(tmp_path, "secretid", "private.example", elements="secret")
        stream = StringIO()
        with patch.object(sys, "argv", ["split_audit", "--snapshots-dir", str(tmp_path), "--strict"]), redirect_stdout(stream):
            self.assertEqual(main(), 1)
        report = json.loads(stream.getvalue())
        assert report["invalid_snapshots"] == 1
        assert all(isinstance(v, int) for v in report.values())


    def test_explicit_lineage(self):
        tmp_path = self.folder
        catalogs = _catalog(tmp_path, _row("held", "held.example", "val"))
        _snapshot(tmp_path, "a", "a.example", augmentation_parent="held", template_cluster="cluster")
        _snapshot(tmp_path, "b", "b.example", template_cluster="cluster", trajectory_id="track")
        _snapshot(tmp_path, "c", "c.example", trajectory_id="track")
        _snapshot(tmp_path, "orphan", "d.example", augmentation_parent="missing")
        result = audit_snapshots(tmp_path, catalogs=catalogs)
        self.assertEqual(result.blocked_roots, {"held.example", "a.example", "b.example", "c.example", "d.example"})
        self.assertFalse(result.allowed_paths)

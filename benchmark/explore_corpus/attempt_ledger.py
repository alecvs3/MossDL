"""Append-only, local-only Explore audit records. No raw page or request payloads."""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path
from typing import TYPE_CHECKING

from benchmark.explore_corpus.loader import CorpusEntry
from engine.explore_features import _has_signed_token_params
from scripts.data_factory import DEFAULT_FACTORY_DIR

DEFAULT_LEDGER_PATH = DEFAULT_FACTORY_DIR / 'attempts.sqlite'

if TYPE_CHECKING:
    from benchmark.explore_corpus.live_runner import LiveSiteOutcome

_STATUSES = {
    "pass_direct", "pass_plugin", "pass_multipart", "bucket_a_ranking",
    "bucket_b_plugin_gap", "bucket_c_mechanics", "bucket_d_gate", "dead_upstream",
}
_FAILURES = {"runner_error", "capture_error", "interrupted", "abandoned"}
_SCHEMA = """
CREATE TABLE IF NOT EXISTS attempts (
    attempt_id TEXT PRIMARY KEY,
    site_key TEXT NOT NULL,
    split TEXT NOT NULL CHECK(split IN ('train','val')),
    started_ns INTEGER,
    ingested_ns INTEGER NOT NULL,
    source_sha256 TEXT UNIQUE,
    schema_version INTEGER NOT NULL DEFAULT 1,
    CHECK ((started_ns IS NULL) = (source_sha256 IS NOT NULL))
);
CREATE TABLE IF NOT EXISTS terminals (
    attempt_id TEXT PRIMARY KEY REFERENCES attempts,
    state TEXT NOT NULL CHECK(state IN ('finished','failed','legacy')),
    reason TEXT NOT NULL,
    ended_ns INTEGER,
    candidate_count INTEGER NOT NULL CHECK(candidate_count >= 0),
    elapsed_ms INTEGER
);
CREATE TABLE IF NOT EXISTS candidates (
    attempt_id TEXT NOT NULL REFERENCES attempts,
    ordinal INTEGER NOT NULL CHECK(ordinal >= 0),
    features_json TEXT NOT NULL,
    PRIMARY KEY(attempt_id, ordinal)
);
CREATE TRIGGER IF NOT EXISTS candidates_sealed BEFORE INSERT ON candidates
WHEN EXISTS(SELECT 1 FROM terminals WHERE attempt_id=NEW.attempt_id)
BEGIN
    SELECT RAISE(ABORT, 'attempt already closed');
END;
"""


def _site_key(site_id: str) -> str:
    return hashlib.sha256(site_id.encode("utf-8")).hexdigest()


def _flag(value: object) -> bool | None:
    return value if type(value) is bool else None


def _geometry(value: object) -> int | None:
    if type(value) in (int, float) and -65536 <= value <= 65536:
        return round(value / 8) * 8
    return None


def _features(element: dict) -> str:
    """All keys are fixed. null means unobserved, including unsupported values."""
    box = element.get("bbox")
    box = box if isinstance(box, dict) else {}
    features = {
        name: _flag(element.get(name)) for name in (
            "is_chrome", "is_shortlink", "above_fold", "newly_appeared",
            "became_enabled", "href_mutated", "is_multipart", "in_shadow",
        )
    }
    for name in ("visible", "disabled"):
        features["is_" + name] = _flag(element.get("is_" + name, element.get(name)))
    aria = element.get("aria_disabled")
    features["aria_disabled"] = {"true": True, "false": False}.get(aria) if isinstance(aria, str) else _flag(aria)
    for key in ("width", "height", "top", "left"):
        features["bbox_" + key] = _geometry(
            element.get("bbox_" + key, box.get(key, box.get({"top": "y", "left": "x"}.get(key, key))))
        )
    for key, choices in (
        ("tag", ("a", "button", "input", "form", "div", "span", "img")),
        ("method", ("get", "post")),
        ("dom_region", ("main", "nav", "header", "footer", "aside")),
    ):
        value = element.get(key)
        features[key] = value.lower() if isinstance(value, str) and value.lower() in choices else None
    url = element.get("target_url")
    features["has_signed_token_params"] = None
    if isinstance(url, str) and url:
        try:
            features["has_signed_token_params"] = _has_signed_token_params(url)
        except ValueError:
            # Invalid URLs contribute missing data. Never persist their contents.
            features["has_signed_token_params"] = None
    return json.dumps(features, sort_keys=True, separators=(",", ":"))


class AttemptLedger:
    """Commit starts immediately. Serialize independent workers only during writes."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=30)
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def start(self, entry: CorpusEntry) -> str:
        if entry.split not in ("train", "val"):
            raise ValueError("only training and validation observations may be recorded")
        attempt_id = uuid.uuid4().hex
        now = time.time_ns()
        with closing(self._connect()) as db, db:
            db.execute(
                "INSERT INTO attempts(attempt_id,site_key,split,started_ns,ingested_ns) VALUES(?,?,?,?,?)",
                (attempt_id, _site_key(entry.id), entry.split, now, now),
            )
        return attempt_id

    def finish(self, attempt_id: str, outcome: LiveSiteOutcome, elements: list[dict]) -> None:
        if outcome.status not in _STATUSES | {"runner_error"}:
            raise ValueError("unrecognized outcome status")
        rows = [_features(element) for element in elements]
        state = "failed" if outcome.status == "runner_error" else "finished"
        self._close(attempt_id, state, outcome.status, rows, int(outcome.elapsed_ms),
                    (_site_key(outcome.id), outcome.split))

    def fail(self, attempt_id: str, reason: str) -> None:
        self._close(attempt_id, "failed", reason if reason in _FAILURES else "unknown_error", [], None, None)

    def _close(self, attempt_id: str, state: str, reason: str, rows: list[str],
               elapsed_ms: int | None, identity: tuple[str, str] | None) -> None:
        terminal = (state, reason, len(rows), elapsed_ms)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            key = db.execute("SELECT site_key,split FROM attempts WHERE attempt_id=?", (attempt_id,)).fetchone()
            if key is None or (identity is not None and key != identity):
                raise ValueError("unknown attempt or mismatched outcome")
            prior = db.execute(
                "SELECT state,reason,candidate_count,elapsed_ms FROM terminals WHERE attempt_id=?", (attempt_id,)
            ).fetchone()
            if prior is not None:
                stored = db.execute(
                    "SELECT features_json FROM candidates WHERE attempt_id=? ORDER BY ordinal", (attempt_id,)
                )
                if prior == terminal and [row[0] for row in stored] == rows:
                    return
                raise ValueError("conflicting terminal event")
            self._publish(db, attempt_id, state, reason, rows, elapsed_ms)

    @staticmethod
    def _publish(db: sqlite3.Connection, attempt_id: str, state: str, reason: str,
                 rows: list[str], elapsed_ms: int | None) -> None:
        db.executemany("INSERT INTO candidates VALUES(?,?,?)",
                       ((attempt_id, i, row) for i, row in enumerate(rows)))
        db.execute(
            "INSERT INTO terminals(attempt_id,ended_ns,state,reason,candidate_count,elapsed_ms) VALUES(?,?,?,?,?,?)",
            (attempt_id, None if state == "legacy" else time.time_ns(), state, reason, len(rows), elapsed_ms),
        )

    def import_snapshots(self, snapshots_dir: Path) -> dict[str, int]:
        """Import exactly the bytes admitted by the split audit, once per digest."""
        from benchmark.explore_corpus.split_audit import audit_snapshots

        if not snapshots_dir.is_dir():
            raise ValueError("missing snapshot directory")
        audit = audit_snapshots(snapshots_dir)
        imported = 0
        with closing(self._connect()) as db:
            for path, record in audit.allowed_records.items():
                digest = audit.allowed_digests[path]
                rows = [_features(element) for element in record["elements"]]
                attempt_id = uuid.uuid4().hex
                with db:
                    result = db.execute("""
                        INSERT INTO attempts(attempt_id,site_key,split,ingested_ns,source_sha256)
                        VALUES(?,?,'train',?,?) ON CONFLICT(source_sha256) DO NOTHING
                    """, (attempt_id, _site_key(record["site_id"].strip()), time.time_ns(), digest))
                    if result.rowcount:
                        self._publish(db, attempt_id, "legacy", "outcome_unknown", rows, None)
                        imported += 1
        return {**audit.summary(), "imported": imported, "already_imported": len(audit.allowed_records) - imported}

    def stats(self) -> dict[str, int]:
        with closing(self._connect()) as db:
            db.row_factory = sqlite3.Row
            return dict(db.execute("""
                SELECT count(*) AS attempts,
                       count(*) - count(state) AS open,
                       count(CASE WHEN state='legacy' THEN 1 END) AS legacy,
                       count(CASE WHEN state='finished' THEN 1 END) AS finished,
                       count(CASE WHEN state='failed' THEN 1 END) AS failed,
                       count(CASE WHEN state='finished' AND candidate_count=0 THEN 1 END) AS empty,
                       coalesce(sum(candidate_count),0) AS candidates
                FROM attempts LEFT JOIN terminals USING(attempt_id)
            """).fetchone())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER_PATH)
    parser.add_argument("--import-snapshots", type=Path, metavar="DIR")
    args = parser.parse_args()
    try:
        ledger = AttemptLedger(args.ledger)
        result = {}
        if args.import_snapshots is not None:
            result["import"] = ledger.import_snapshots(args.import_snapshots)
        result["stats"] = ledger.stats()
    except (ValueError, OSError, sqlite3.Error):
        parser.error("unable to read the snapshot registry or access the attempt ledger")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()

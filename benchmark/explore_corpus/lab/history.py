"""Durable decision history for owned SampleApp experiments only.

Each method commits before returning. Missing transitions identify interrupted
actions. Input identifiers for runs, policies and tasks must be local codes.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path

from benchmark.explore_corpus.attempt_ledger import _flag, _geometry

_SCHEMA = """
CREATE TABLE IF NOT EXISTS lab_attempts (
    attempt_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, task_id TEXT NOT NULL,
    layout TEXT NOT NULL, policy TEXT NOT NULL, engine TEXT NOT NULL,
    seed INTEGER NOT NULL, started_ns INTEGER NOT NULL, schema_version INTEGER DEFAULT 1
);
CREATE INDEX IF NOT EXISTS lab_by_run ON lab_attempts (run_id);
CREATE TABLE IF NOT EXISTS lab_steps (
    attempt_id TEXT NOT NULL REFERENCES lab_attempts,
    seq INTEGER NOT NULL CHECK(seq>=0), stage TEXT NOT NULL, candidates TEXT NOT NULL,
    chosen_index INTEGER, action TEXT NOT NULL, elapsed_ms REAL NOT NULL,
    observed_ns INTEGER NOT NULL, PRIMARY KEY(attempt_id,seq)
);
CREATE TABLE IF NOT EXISTS lab_transitions (
    attempt_id TEXT NOT NULL, seq INTEGER NOT NULL, result TEXT NOT NULL,
    transition_ms REAL NOT NULL, transitioned_ns INTEGER NOT NULL,
    PRIMARY KEY(attempt_id,seq), FOREIGN KEY(attempt_id,seq) REFERENCES lab_steps
);
CREATE TABLE IF NOT EXISTS lab_outcomes (
    attempt_id TEXT PRIMARY KEY REFERENCES lab_attempts, decision TEXT NOT NULL,
    correct INTEGER NOT NULL, reason TEXT NOT NULL, evidence TEXT NOT NULL, ended_ns INTEGER NOT NULL
);
"""
_STAGES = {"static", "release", "platform", "architecture", "format", "project", "version", "asset", "confirm"}
_FINAL = {"select", "download", "clarify", "defer", "error"}
_TOKENS = {
    "version": ("1.9", "2.0", "2.1"),
    "platform": ("Windows", "Linux"),
    "arch": ("x64", "arm64"),
    "format": ("installer", "portable"),
    "mirror": ("Mirror A", "Mirror B", "Archive"),
}


def _code(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", value):
        raise ValueError("expected a local experiment code")
    return value


def _duration(ms: float) -> float:
    if type(ms) not in (int, float) or not math.isfinite(ms) or ms < 0:
        raise ValueError("invalid elapsed time")
    return ms


def _minimize(item: dict, ordinal: int) -> dict:
    text = " " + " ".join((item.get("text") or "").lower().split()) + " "
    tag = (item.get("tag") or "").lower()
    box = item.get("bbox") or {}
    if not isinstance(box, dict):
        box = {}
    score = item.get("score")
    result = {
        "ordinal": ordinal,
        "score": score if type(score) in (int, float) and math.isfinite(score) else None,
        "newly_appeared": _flag(item.get("newly_appeared")),
        "became_enabled": _flag(item.get("became_enabled")),
        "tag": tag if tag in ("button", "a") else None,
        "visible": _flag(item.get("visible")),
        "disabled": _flag(item.get("disabled")),
        "bbox": {k: _geometry(box.get(k)) for k in ("x", "y", "width", "height")},
    }
    for name, choices in _TOKENS.items():
        matches = [token for token in choices if f" {token.lower()} " in text]
        result[name] = matches[0] if len(matches) == 1 else None
    if item.get("catalog_option"):
        result["label_digest"] = hashlib.sha256(text.strip().encode()).hexdigest()
    return result


class History:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.executescript(_SCHEMA)

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def start(self, run_id, task_id, layout, policy, engine, seed):
        if type(seed) is not int or layout not in ("static", "dynamic", "catalog"):
            raise ValueError("invalid fixture or seed")
        attempt_id = uuid.uuid4().hex
        with closing(self._connect()) as db, db:
            db.execute("""
                INSERT INTO lab_attempts(attempt_id, run_id, task_id, layout, policy, engine, seed, started_ns)
                VALUES(?,?,?,?,?,?,?,?)
            """, (attempt_id, _code(run_id), _code(task_id), layout, _code(policy),
                  _code(engine), seed, time.time_ns()))
        return attempt_id

    @staticmethod
    def _last(db, attempt_id):
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("""
            SELECT 1 FROM lab_attempts LEFT JOIN lab_outcomes USING(attempt_id)
            WHERE attempt_id=? AND decision IS NULL
        """, (attempt_id,)).fetchone():
            raise ValueError("unknown or sealed attempt")
        return db.execute("""
            SELECT seq, action, result FROM lab_steps LEFT JOIN lab_transitions USING(attempt_id,seq)
            WHERE attempt_id=? ORDER BY seq DESC LIMIT 1
        """, (attempt_id,)).fetchone()

    def step(self, attempt_id, seq, stage, candidates, chosen_id, action, elapsed_ms):
        if stage not in _STAGES or action not in _FINAL | {"click"} or type(seq) is not int:
            raise ValueError("invalid step")
        ids = [item.get("id") for item in candidates]
        if any(not isinstance(x, str) or not x for x in ids) or len(set(ids)) != len(ids):
            raise ValueError("missing or ambiguous local ID")
        if (action in {"click", "download", "select"}) != (chosen_id is not None):
            raise ValueError("choice required only for click and download")
        selected = ids.index(chosen_id) if chosen_id is not None else None
        rows = [_minimize(item, i) for i, item in enumerate(candidates)]
        with closing(self._connect()) as db, db:
            last = self._last(db, attempt_id)
            if seq != (last["seq"] + 1 if last else 0) or (last and last["result"] != "changed"):
                raise ValueError("unexpected step or previous transition incomplete")
            db.execute("INSERT INTO lab_steps VALUES(?,?,?,?,?,?,?,?)",
                       (attempt_id, seq, stage, json.dumps(rows, separators=(",", ":")),
                        selected, action, _duration(elapsed_ms), time.time_ns()))

    def transition(self, attempt_id, seq, result, elapsed_ms):
        with closing(self._connect()) as db, db:
            last = self._last(db, attempt_id)
            if not last or type(seq) is not int or last["seq"] != seq or last["result"] is not None:
                raise ValueError("no corresponding pending step")
            expected = "changed" if last["action"] == "click" else last["action"]
            if result not in ("error", expected):
                raise ValueError("transition disagrees with action")
            db.execute("INSERT INTO lab_transitions VALUES(?,?,?,?,?)",
                       (attempt_id, seq, result, _duration(elapsed_ms), time.time_ns()))

    def finish(self, attempt_id, decision, verdict):
        correct = verdict["correct"]
        if decision not in _FINAL or type(correct) is not bool or (decision == "error" and correct):
            raise ValueError("invalid terminal decision")
        evidence = verdict.get("evidence") or {}
        hashes = evidence.get("sha256", [])
        if not isinstance(hashes, list) or not all(re.fullmatch("[0-9a-f]{64}", h) for h in hashes):
            raise ValueError("invalid digest evidence")
        with closing(self._connect()) as db, db:
            last = self._last(db, attempt_id)
            if decision != "error" and (not last or last["result"] != decision):
                raise ValueError("terminal transition required")
            db.execute("INSERT INTO lab_outcomes VALUES(?,?,?,?,?,?)",
                       (attempt_id, decision, int(correct), _code(verdict["reason"]),
                        json.dumps({"sha256": hashes, "count": len(hashes)}), time.time_ns()))

    def replay(self, attempt_id):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN")
            row = db.execute("""
                SELECT * FROM lab_attempts LEFT JOIN lab_outcomes USING(attempt_id) WHERE attempt_id=?
            """, (attempt_id,)).fetchone()
            if not row:
                raise ValueError("unknown attempt")
            data = dict(row)
            if row["correct"] is not None:
                data["correct"] = bool(row["correct"])
                data["evidence"] = json.loads(row["evidence"])
            data["steps"] = [
                dict(step, candidates=json.loads(step["candidates"])) for step in db.execute("""
                    SELECT * FROM lab_steps LEFT JOIN lab_transitions USING(attempt_id,seq)
                    WHERE attempt_id=? ORDER BY seq
                """, (attempt_id,))
            ]
            return data

"""How long will a trial take? Past results first, theory when there are none.

History is every ``results/*.jsonl``, newest first: the first file holding records of the
same (scenario, policy, client, mode) with the same payload and server profile wins. Trials
of this run replace it as they finish. Estimates only drive the plan and the ETA; they never
decide what is measured.
"""

from __future__ import annotations

import json
import statistics
from collections import defaultdict
from pathlib import Path

from . import stopping
from .events import SUFFIX

MiB = 1024 * 1024
# Shipped per-file connection defaults (METHODOLOGY 1.2, adapters): the theory fallback only.
DEFAULT_CONNECTIONS = {"aria2": 1, "jdownloader": 1, "motrix": 64, "persepolis": 64, "fdm": 15}
UNSHAPED_RATE, PER_FILE_S, OVERHEAD_S = 100 * MiB, 0.1, 6.0


def duration(record: dict) -> float | None:
    """Seconds the trial window lasted, also for failed ones (they cost time too)."""
    total = record["timing"]["total_s"]
    return total if total is not None else (record.get("resources") or {}).get("duration_s")


def theory(scenario, client: str, policy: str, connections: int) -> float:
    if scenario.kind == "idle":
        return scenario.idle_seconds
    profile = scenario.profile
    conns = connections if policy == "equalized" else DEFAULT_CONNECTIONS.get(client, 8)
    if profile.max_conns:
        conns = min(conns, profile.max_conns)
    rate = UNSHAPED_RATE
    if profile.conn_rate:
        rate = min(rate, profile.conn_rate * (conns if profile.ranges else 1))
    if profile.total_rate:
        rate = min(rate, profile.total_rate)
    count = max(1, len(scenario.files))
    seconds = scenario.total_bytes / rate + count * (PER_FILE_S + profile.latency_ms / 1000)
    return min(seconds, scenario.timeout_s)


class Estimator:
    def __init__(self, results_dirs: set[Path]) -> None:
        self._history: dict[tuple, list[float]] = {}      # cell key -> durations, newest file only
        self._gaps: dict[str, list[float]] = {}           # client -> untimed seconds around a trial
        self._live: dict[tuple, list[float]] = defaultdict(list)
        self._live_gaps: dict[str, list[float]] = defaultdict(list)
        files = [p for folder in results_dirs for p in folder.glob("*.jsonl") if not p.name.endswith(SUFFIX)]
        for path in sorted(files, key=lambda p: p.stat().st_mtime, reverse=True):
            self._load(path)

    def _load(self, path: Path) -> None:
        cells, warm, gaps, skipped, previous = defaultdict(list), defaultdict(list), defaultdict(list), 0, None
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                record = json.loads(line)
                key, timing, seconds = self._record_key(record), record["timing"], duration(record)
            except (ValueError, KeyError, TypeError):
                skipped += 1  # another run may be appending its last line right now; reported below
                continue
            if seconds is None:
                continue  # unsupported: no trial ran, so it has no duration to learn from
            if not (record.get("noise") or {}).get("rejected"):
                (warm if record["warmup"] else cells)[key].append(seconds)
            if previous and timing["submitted_at"] and 0 < timing["submitted_at"] - previous < 60:
                gaps[record["client"]["adapter"]].append(timing["submitted_at"] - previous)
            previous = timing["completed_at"]
        if skipped:
            print(f"[plan] {path.name}: {skipped} line(s) not readable as records, ignored for estimates", flush=True)
        for source in (cells, warm):  # a warm-up duration is used only if nothing was measured
            for key, values in source.items():
                self._history.setdefault(key, values)
        for client, values in gaps.items():
            self._gaps.setdefault(client, values)

    @staticmethod
    def _record_key(record: dict) -> tuple:
        scenario, client = record["scenario"], record["client"]
        return (scenario["name"], scenario["total_bytes"], json.dumps(scenario["profile"], sort_keys=True),
                client["policy"], client["adapter"], client.get("mode"))

    @staticmethod
    def _key(cell) -> tuple:
        scenario = cell.scenario
        return (scenario.name, scenario.total_bytes, json.dumps(scenario.profile.to_dict(), sort_keys=True),
                cell.policy, cell.client, cell.mode)

    def observe(self, cell, record: dict, wall_s: float) -> None:
        seconds = duration(record)
        if seconds is None:
            return  # nothing was timed (e.g. prepare failed), so nothing to learn
        self._live[self._key(cell)].append(seconds)
        self._live_gaps[cell.client].append(max(0.0, wall_s - seconds))

    def trial_s(self, cell, connections: int) -> float:
        """Expected wall-clock cost of one trial, including prepare/verify/cleanup."""
        key = self._key(cell)
        values = self._live.get(key) or self._history.get(key)
        base = statistics.median(values) if values else theory(cell.scenario, cell.client, cell.policy, connections)
        gaps = self._live_gaps.get(cell.client) or self._gaps.get(cell.client)
        return base + (statistics.median(gaps) if gaps else OVERHEAD_S)

    def rounds(self, cell) -> int:
        """Measured rounds the cell will probably take in all (exact in fixed mode)."""
        rule = cell.rule
        if not rule.adaptive:
            return rule.max_trials
        if cell.stop:
            return len(cell.rounds)
        totals = cell.totals or self._history.get(self._key(cell)) or []
        width = stopping.half_width(totals)
        if width is None and len(totals) == 2:  # too few for an interval; their spread is the best guess
            width = (max(totals) - min(totals)) / 2 / statistics.median(totals)
        if width is None and cell.scenario.profile.conn_rate:
            width = 0.0  # the server paces every client, so repeats barely differ
        slow = rule.slow_cap_s is not None and bool(totals) and statistics.median(totals) > rule.slow_cap_s
        likely = rule.min_trials if slow or (width is not None and width <= rule.ci_target) else rule.max_trials
        return min(rule.max_trials, max(likely, len(cell.rounds) + 1))

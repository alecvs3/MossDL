"""Live state of one run, read from the files the runner writes.

Preferred source: ``<run>.events.jsonl``. Runs without it fall back to the result records
(``<run>.jsonl``), the plan in ``<run>.env.json`` and the ``.log``.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import deque
from pathlib import Path

from .. import adapters
from . import paths, plan as planning, procs

log = logging.getLogger("dashboard.progress")
FEED = 80
NAMES = {cls.name: cls.display_name for cls in adapters.REGISTRY.values()}
_UNAVAILABLE = re.compile(r"^\[(\w+)\] unavailable: (.*)")
_trackers: dict[str, "Tracker"] = {}
_trackers_lock = threading.Lock()


class Tail:
    """New complete lines of a growing file; a half-written last line is kept for the next call."""

    def __init__(self, path: Path) -> None:
        self.path, self.offset, self.rest = path, 0, b""

    def lines(self) -> list[str]:
        if not self.path.is_file() or self.path.stat().st_size <= self.offset:
            return []
        with self.path.open("rb") as handle:
            handle.seek(self.offset)
            data = self.rest + handle.read()
            self.offset = handle.tell()
        *complete, self.rest = data.split(b"\n")
        return [line.decode("utf-8", "replace").rstrip("\r") for line in complete if line.strip()]


def trial_from_record(record: dict) -> dict:
    noise, res = record.get("noise") or {}, record.get("resources") or {}
    rate, peak = record["throughput"]["goodput_bytes_per_s"], res.get("peak_tree_wset_bytes")
    start = record["timing"].get("submitted_at")
    duration = noise.get("duration_s") or record["timing"]["total_s"]
    return {"scenario": record["scenario"]["name"], "policy": record["client"]["policy"],
            "client": record["client"]["adapter"], "round": record["round"], "warmup": record["warmup"],
            "status": record["status"], "mibs": rate / 2**20 if rate else None,
            "total_s": record["timing"]["total_s"], "cpu_s": res.get("cpu_seconds"),
            "rss_mib": peak / 2**20 if peak else None, "noise_pct": noise.get("outside_cpu_pct_machine"),
            "rejected": bool(noise.get("rejected")), "error": record.get("error"), "duration_s": duration,
            "start": start, "end": start + duration if start and duration else None}


class Tracker:
    def __init__(self, rid: str) -> None:
        self.rid, self.lock = rid, threading.Lock()
        self.version = 0
        self._reset("events" if paths.file(rid, "events.jsonl").is_file() else "records")

    def _reset(self, source: str) -> None:
        self.source = source
        self.tail = Tail(paths.file(self.rid, "events.jsonl" if source == "events" else "jsonl"))
        self.log_tail, self.log_lines = Tail(paths.file(self.rid, "log")), deque(maxlen=40)
        self.bad_lines = self.unknown_events = 0
        self.feed: deque = deque(maxlen=FEED)
        self.finished = False
        self._new_plan(None)

    def _new_plan(self, plan: planning.Plan | None) -> None:
        self.plan = plan
        self.done: set = set()
        self.done_order: list = []
        self.skipped: set = set()          # (scenario, policy, client) recorded as unsupported
        self.trials: list[dict] = []
        self.noise: list[dict] = []
        self.unavailable: dict[str, str] = {}
        self.current: dict | None = None
        self.first_t = self.last_t = self.eta = self.total = None
        self.index = 0                     # trials finished, by the runner's own count
        self.refused: list[str] = []
        self.finished = False

    # -- reading -----------------------------------------------------------------------
    def refresh(self) -> None:
        with self.lock:
            if self.source == "records" and paths.file(self.rid, "events.jsonl").is_file():
                self._reset("events")  # a resumed older run now writes events
            before = (self.tail.offset, self.log_tail.offset)
            if self.plan is None and self.source == "records":
                args = paths.read_json(paths.file(self.rid, "env.json")).get("argv")
                self.plan = planning.Plan.from_args(args) if args else None
            for line in self.tail.lines():
                try:
                    item = json.loads(line)
                    self._event(item) if self.source == "events" else self._trial(trial_from_record(item))
                except (ValueError, KeyError, TypeError, AttributeError) as exc:
                    self.bad_lines += 1
                    log.warning("%s: unreadable line (%s): %.120s", self.tail.path.name, exc, line)
            for line in self.log_tail.lines():
                self.log_lines.append(line)
                self._log_line(line)
            if (self.tail.offset, self.log_tail.offset) != before:
                self.version += 1

    def _log_line(self, line: str) -> None:
        match = _UNAVAILABLE.match(line)
        if match and match[1] in NAMES:
            self.unavailable.setdefault(match[1], match[2])
        if self.source == "records":
            if line.startswith("results: "):
                self.finished = True
            elif line.startswith("[dashboard] ") and "harness.runner" in line:
                self.finished = False  # resumed

    def _event(self, event: dict) -> None:
        kind, when = event.get("type"), event.get("t")
        if when:
            self.first_t, self.last_t = self.first_t or when, when
        if kind == "plan":
            args = event.get("args") if isinstance(event.get("args"), dict) else {}
            args = {**args, "scenario": event.get("scenarios"), "client": event.get("clients")}
            self._new_plan(planning.Plan.from_args(args))
            self.total, self.eta = event.get("total_trials"), event.get("est_seconds")
            self.first_t = self.last_t = when
        elif kind == "trial_start":
            self.index, self.total = (event.get("index") or 1) - 1, event.get("total")
            self.eta = event.get("eta_seconds")
            self.current = {**{k: event.get(k) for k in ("scenario", "policy", "round", "warmup", "index", "total",
                                                         "est_seconds")},
                            "client": event.get("client"), "started": when, "inferred": False}
        elif kind == "trial_end":
            started = self.current.get("started") if self.current else None
            self._trial({**{k: event.get(k) for k in ("scenario", "policy", "round", "warmup", "status", "total_s",
                                                      "cpu_s", "rejected", "error")},
                         "client": event.get("client"), "mibs": event.get("goodput_mibs"),
                         "rss_mib": event.get("peak_rss_mib"), "noise_pct": event.get("noise_avg_pct"),
                         "duration_s": when - started if when and started else event.get("total_s"),
                         "start": started, "end": when})
            if self.current and not event.get("rejected"):
                self.index += 1
                self.eta = max(0.0, (self.eta or 0.0) - (self.current["est_seconds"] or 0.0))
            self.current = None
        elif kind == "noise_reject":
            self.noise.append({"client": event.get("client"), **{k: event.get(k) for k in (
                "scenario", "round", "avg_pct", "threshold", "attempt")}})
        elif kind == "client_unavailable":
            self.unavailable[event.get("client")] = str(event.get("reason"))
        elif kind == "run_end":
            self.finished, self.current = event.get("completed") is not False, None
        elif kind == "resume_refused":
            self.refused = [str(reason) for reason in event.get("reasons") or []]
        elif kind not in ("scenario_start", "scenario_end", "heartbeat"):
            self.unknown_events += 1
            log.warning("%s: unknown event type %r", self.rid, kind)

    def _trial(self, trial: dict) -> None:
        key = (trial["scenario"], trial["policy"], trial["client"], trial["round"])
        self.feed.append(trial)
        self.trials.append(trial)
        if self.source == "records":
            self.first_t = self.first_t or trial["start"]
            self.last_t = trial["end"] or self.last_t
        if trial["status"] == "unsupported":
            self.skipped.add(key[:3])
            self.unavailable.setdefault(trial["client"], trial["error"] or "unsupported")
        elif trial["rejected"]:
            if self.source == "records":  # the events file reports these itself (noise_reject)
                self.noise.append({"client": trial["client"], "scenario": trial["scenario"], "round": trial["round"],
                                   "avg_pct": trial["noise_pct"], "threshold": None, "attempt": None})
        elif key not in self.done:
            self.done.add(key)
            self.done_order.append(key)

    # -- reporting ---------------------------------------------------------------------
    def snapshot(self) -> dict:
        self.refresh()
        runner = procs.runner_for(self.rid)
        with self.lock:
            plan, current, eta = self.plan, self.current, None
            if self.source == "events":
                done, total = self.index, self.total
                eta = None if self.eta is None else {"seconds": self.eta, "basis": "planned"}
            else:
                known = set(plan.keys()) if plan else set()
                done, total = len(self.done), len(known) or None
                done = len(self.done & known) + sum(1 for k in known if k[:3] in self.skipped) if plan else done
                wall = self.last_t - self.first_t if self.last_t and self.first_t else None
                eta = planning.eta(plan, self.done, self.skipped, self.trials, wall) if plan else None
            if plan and runner and self.source == "records":
                key = planning.infer_current(plan, self.done_order, self.skipped)
                if key:
                    current = {"scenario": key[0], "policy": key[1], "client": key[2], "round": key[3],
                               "warmup": key[3] < plan.warmup, "started": self.last_t, "inferred": True}
            complete = self.source == "records" and bool(plan) and not planning.unfinished(plan, self.done, self.skipped)
            state = "running" if runner else "finished" if self.finished or complete else "interrupted"
            return {"run_id": self.rid, "state": state, "stopping": procs.stopping(self.rid), "source": self.source,
                    "pid": runner["pid"] if runner else None, "started": runner["started"] if runner else self.first_t,
                    "plan": plan.to_dict() if plan else None, "total": total, "done": min(done, total) if total else done,
                    "eta": eta if runner else None, "refused": self.refused,
                    "current": current if runner else None, "feed": list(self.feed)[::-1],
                    "noise_rejections": self.noise[-30:][::-1], "noise_count": len(self.noise),
                    "counts": self._counts(), "unavailable": self.unavailable, "log_tail": list(self.log_lines)[-12:],
                    "last_event": self.last_t, "bad_lines": self.bad_lines, "unknown_events": self.unknown_events,
                    "now": time.time(), "version": self.version}

    def _counts(self) -> dict:
        out: dict[str, int] = {}
        for trial in self.trials:
            label = "rejected" if trial["rejected"] else trial["status"]
            out[label] = out.get(label, 0) + 1
        return out


def tracker(rid: str) -> Tracker:
    rid = paths.run_id(rid)
    with _trackers_lock:
        if rid not in _trackers:
            _trackers[rid] = Tracker(rid)
        return _trackers[rid]

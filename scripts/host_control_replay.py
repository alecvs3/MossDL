"""Replay a real MossDL session through both host-control engines, offline.

Reads an installed app's data folder read-only (``downloads.sqlite3`` task
history and ``logs/engine.jsonl``) and asks the Python and the Rust decisions
the same questions at the same (virtual) moments the real session reached them:

* package holds: after every real state change in a multi-part package,
* link-grab pacing: at every real start of a link-grab, with the real rejections,
* throughput width: after every real transfer, with its real size and duration,
* cooldowns: every real failure through the host-pressure classifier.

Nothing is downloaded and the app's files are never written. Rust answers come
from a fresh ``transfer-core`` process (build it first with
``cargo build --release --features helper-bins``).

    python scripts/host_control_replay.py [--data-dir DIR] [--json OUT]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from engine.concurrency_auditor import classify_host_pressure  # noqa: E402
from engine.limits import AdaptiveHostWindow  # noqa: E402
from engine.multipart_gate import Member, payload_decision, sibling_decision  # noqa: E402
from engine.resolve_stagger import ResolveStaggerController  # noqa: E402
from engine.rust_session import session  # noqa: E402

STAGGER_S = 2.0  # same fixed stagger for both engines: the replay compares rules, not jitter
EVER_PROVEN = {"preflight", "downloading", "verifying", "postprocessing", "completed"}


class _NoBreaker:
    """Lets the real AdaptiveHostWindow run on its own (no breaker, no host_control)."""

    def breaker_admission_limit(self, _host: str) -> None:
        return None


def rust(method: str, params: dict) -> dict:
    result, _generation = session().request(method, params, timeout=5.0)
    return result


def load(data_dir: Path, log_file: Path | None = None) -> dict:
    con = sqlite3.connect(f"file:{data_dir / 'downloads.sqlite3'}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    tasks = {r["id"]: {"host": (urlsplit(r["source_url"]).hostname or "").lower(), "size": int(r["size"] or 0),
                       "package": r["package_key"] or "", "part": int(r["package_part_number"] or 0)}
             for r in con.execute("select * from tasks")}
    transitions = [dict(r) for r in con.execute(
        "select task_id, from_state, to_state, created_at from task_transitions order by created_at, id")]
    retries = [dict(r) for r in con.execute(
        "select task_id, category, status_code, error, created_at from retry_attempts order by created_at")]
    con.close()
    if not transitions:
        return {"tasks": tasks, "transitions": [], "retries": retries,
                "admissions": [], "outcomes": [], "window": (0, 0)}
    lo, hi = transitions[0]["created_at"] - 60, transitions[-1]["created_at"] + 60
    admissions, outcomes = [], []
    with open(log_file or (data_dir / "logs" / "engine.jsonl"), encoding="utf-8", errors="replace") as log:
        for line in log:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            at = event.get("epoch_ms", 0) / 1000
            if not lo <= at <= hi:
                continue
            message, ctx = event.get("message", ""), event.get("context") or {}
            if "[TRANSFER_ADMISSION_GRANTED]" in message and ctx.get("task_id") in tasks:
                window = ctx.get("host_window") or {}
                admissions.append({"at": at, "task": ctx["task_id"], "host": ctx.get("host", ""),
                                   "ceiling": int(window.get("ceiling") or 8),
                                   "requested": int(ctx.get("requested_width") or 1)})
            elif "[TRANSPORT_ATTEMPT]" in message and ctx.get("task_id") in tasks:
                outcomes.append({"at": at, "task": ctx["task_id"], "ok": ctx.get("outcome") == "completed"})
    return {"tasks": tasks, "transitions": transitions, "retries": retries,
            "admissions": admissions, "outcomes": outcomes, "window": (lo + 60, hi - 60)}


def replay_holds(data: dict) -> dict:
    tasks, states = data["tasks"], {}
    proven: set[str] = set()
    last_release: dict[str, float] = {}
    checked = disagreements = 0
    examples: list[dict] = []
    for tr in data["transitions"]:
        tid, at = tr["task_id"], tr["created_at"]
        states[tid] = tr["to_state"]
        if tr["to_state"] in EVER_PROVEN:
            proven.add(tid)
        pkg = tasks.get(tid, {}).get("package")
        if tr["from_state"] == "pending_probe" and tr["to_state"] == "queued" and pkg:
            last_release[pkg] = at
        if not pkg:
            continue
        group = [(i, t) for i, t in tasks.items() if t["package"] == pkg and i in states]
        part1 = min(group, key=lambda g: g[1]["part"])[0]
        members = [Member(i, t["part"], states[i]) for i, t in group]
        rows = [{"id": m.id, "part": m.part, "state": m.state} for m in members]
        since = at - last_release.get(pkg, 0.0)
        py = sibling_decision(members, part1, part1_proven=part1 in proven, since_last_release=since,
                              stagger=STAGGER_S).as_dict()
        rs = rust("orchestrator_package_gate", {"action": "siblings", "part1_id": part1, "members": rows,
                                                "part1_proven": part1 in proven, "since_last_release_s": since,
                                                "stagger_s": STAGGER_S})
        pairs = [("siblings", py, {k: rs[k] for k in py})]
        for m in members:
            if m.state == "preflight":
                pp = payload_decision(m.id, members, timed_out=False).as_dict()
                rp = rust("orchestrator_package_gate", {"action": "payload", "task_id": m.id,
                                                        "members": rows, "timed_out": False})
                pairs.append(("payload", pp, {k: rp[k] for k in pp}))
        for kind, a, b in pairs:
            checked += 1
            if a != b:
                disagreements += 1
                if len(examples) < 5:
                    examples.append({"kind": kind, "at": at, "python": a, "rust": b})
    return {"decisions_compared": checked, "disagreements": disagreements, "examples": examples}


def replay_pacing(data: dict) -> dict:
    tasks, stagger = data["tasks"], ResolveStaggerController()
    events = [("start", tr["created_at"], tasks[tr["task_id"]]["host"], None)
              for tr in data["transitions"]
              if tr["to_state"] == "resolving" and tr["from_state"] != "resolving" and tr["task_id"] in tasks]
    events += [("reject", r["created_at"], tasks.get(r["task_id"], {}).get("host", ""), r) for r in data["retries"]]
    events.sort(key=lambda e: e[1])
    last_start: dict[str, float] = {}
    pairs: list[tuple[float, float]] = []
    rejections = Counter()
    for kind, at, host, retry in events:
        if not host:
            continue
        now_ms = int(at * 1000)
        if kind == "reject":
            reason = f"{retry['category'] or ''} {retry['error'] or ''}"
            rejection = ResolveStaggerController.classify_rejection(retry["status_code"], reason)
            rejections[rejection or "not a pacing signal"] += 1
            stagger.observe_rejection(host, status_code=retry["status_code"], reason=reason)
            if rejection:
                rust("orchestrator_host_pace", {"host": host, "action": "rejection", "kind": rejection, "now_ms": now_ms})
            continue
        elapsed = at - last_start[host] if host in last_start else None
        delay = stagger.delay(host)
        py_wait = max(0.0, delay - elapsed) if elapsed is not None else 0.0
        rs_wait = rust("orchestrator_host_pace", {"host": host, "action": "record", "now_ms": now_ms})["wait_ms"] / 1000
        pairs.append((py_wait, rs_wait))
        last_start[host] = at
    diffs = [r - p for p, r in pairs]
    return {
        "link_grab_starts": len(pairs),
        "both_go_now": sum(1 for p, r in pairs if p == 0 and r == 0),
        "rust_waits_longer": sum(1 for d in diffs if d > 0.25),
        "python_waits_longer": sum(1 for d in diffs if d < -0.25),
        "mean_python_wait_s": round(statistics.mean(p for p, _ in pairs), 2) if pairs else 0,
        "mean_rust_wait_s": round(statistics.mean(r for _, r in pairs), 2) if pairs else 0,
        "max_rust_extra_wait_s": round(max(diffs), 2) if diffs else 0,
        "rejections": dict(rejections),
    }


def replay_width(data: dict) -> dict:
    windows: dict[str, AdaptiveHostWindow] = {}
    started: dict[str, dict] = {}
    in_flight: Counter = Counter()
    timeline: list[dict] = []
    events = [("start", a["at"], a) for a in data["admissions"]] + [("end", o["at"], o) for o in data["outcomes"]]
    for kind, at, ev in sorted(events, key=lambda e: e[1]):
        if kind == "start":
            window = windows.setdefault(ev["host"], AdaptiveHostWindow(ev["ceiling"], host=ev["host"], auditor=_NoBreaker()))
            asyncio.run(window.warm_start(ev["requested"]))
            window.in_flight += 1
            in_flight[ev["host"]] += 1
            started[ev["task"]] = ev
            continue
        start = started.pop(ev["task"], None)
        if start is None:
            continue
        host, seconds = start["host"], max(0.001, at - start["at"])
        size = data["tasks"][ev["task"]]["size"] if ev["ok"] else 0
        active = in_flight[host]
        in_flight[host] -= 1
        asyncio.run(windows[host].release(ev["ok"], bytes_transferred=size, seconds=seconds))
        params = {"host": host, "ok": ev["ok"], "severe": False, "active_width": max(1, active),
                  "ceiling": start["ceiling"]}
        if ev["ok"] and size:
            params["goodput_bps"] = size / seconds * max(1, active)
        rs = rust("orchestrator_host_width_sample", params)
        timeline.append({"at": round(at, 1), "host": host, "active": active, "mb_s": round(size / seconds / 2**20, 1),
                         "python_width": windows[host].window, "rust_width": rs["width"]})
    return {"transfers": len(timeline),
            "python_width_range": [min((t["python_width"] for t in timeline), default=0),
                                   max((t["python_width"] for t in timeline), default=0)],
            "rust_width_range": [min((t["rust_width"] for t in timeline), default=0),
                                 max((t["rust_width"] for t in timeline), default=0)],
            "max_streams_actually_open": max((t["active"] for t in timeline), default=0),
            "same_width": sum(1 for t in timeline if t["python_width"] == t["rust_width"]),
            "timeline": timeline}


def replay_pressure(data: dict) -> dict:
    reasons = Counter()
    for retry in data["retries"]:
        reason = classify_host_pressure(status_code=retry["status_code"], error_text=retry["error"] or "")
        reasons[reason or "not host pressure"] += 1
    return {"failures_checked": sum(reasons.values()), "classified": dict(reasons)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--data-dir", type=Path,
                        default=Path(os.path.expandvars(r"%APPDATA%\ai.transfer.manager")))
    parser.add_argument("--log-file", type=Path, help="optional engine.jsonl path (defaults to <data-dir>/logs/engine.jsonl)")
    parser.add_argument("--json", type=Path, help="also write the full result here")
    args = parser.parse_args()
    data = load(args.data_dir, args.log_file)
    if not data["transitions"]:
        print(json.dumps({"error": "no task_transitions found in database", "tasks": len(data["tasks"])}, indent=2))
        return 0
    result = {
        "session_window_unix": data["window"],
        "tasks": len(data["tasks"]), "hosts": sorted({t["host"] for t in data["tasks"].values()}),
        "holds": replay_holds(data), "pacing": replay_pacing(data),
        "width": replay_width(data), "pressure": replay_pressure(data),
    }
    if args.json:
        args.json.write_text(json.dumps(result, indent=2), encoding="utf-8")
    summary = {k: v for k, v in result.items() if k != "width"}
    summary["width"] = {k: v for k, v in result["width"].items() if k != "timeline"}
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

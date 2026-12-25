#!/usr/bin/env python3
"""Query and merge MossDL unified dev logs (shell.jsonl + engine.jsonl).

Designed for fast, low-noise diagnostics by humans and AI agents.
Zero external dependencies (Python stdlib only).
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

APP_IDENTIFIER = "ai.transfer.manager"
LEVEL_WEIGHTS = {
    "TRACE": 0,
    "DEBUG": 1,
    "INFO": 2,
    "WARN": 3,
    "WARNING": 3,
    "ERROR": 4,
    "FATAL": 5,
    "CRITICAL": 5,
}


def resolve_logs_dir(override: str | None = None) -> Path:
    """Resolve the active dev logs directory matching src-tauri active_data_dir()."""
    if override:
        p = Path(override)
        if p.name == "logs" or (p / "engine.jsonl").is_file() or (p / "shell.jsonl").is_file():
            return p
        return p / "logs"

    env_dev = os.environ.get("MOSSDL_DEV_DATA_DIR", "").strip()
    if env_dev:
        return Path(env_dev) / "logs"

    use_prod = os.environ.get("MOSSDL_USE_PROD_DATA_DIR", "").strip().lower() in {"1", "true", "yes"}
    if sys.platform == "win32":
        base_root = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base_root = Path.home() / "Library" / "Application Support"
    else:
        base_root = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")

    folder = APP_IDENTIFIER if use_prod else f"{APP_IDENTIFIER}-dev"
    return base_root / folder / "logs"


def parse_duration_seconds(spec: str) -> float:
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*", spec.lower())
    if not m:
        raise ValueError(f"invalid duration '{spec}' (expected e.g. 30s, 5m, 2h, 1d)")
    val = float(m.group(1))
    unit = m.group(2) or "s"
    mult = {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}[unit]
    return val * mult


def load_session_meta(logs_dir: Path) -> dict[str, Any] | None:
    session_path = logs_dir / "session.json"
    if not session_path.is_file():
        return None
    try:
        return json.loads(session_path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return None


def _read_jsonl(
    path: Path,
    source_rank: int,
    *,
    tail_bytes: int | None = None,
    min_epoch_ms: int | None = None,
    max_epoch_ms: int | None = None,
) -> list[tuple[int, int, int, dict[str, Any]]]:
    if not path.is_file():
        return []
    rows: list[tuple[int, int, int, dict[str, Any]]] = []
    with path.open("rb") as fh:
        if tail_bytes is not None:
            size = fh.seek(0, os.SEEK_END)
            if size > tail_bytes:
                fh.seek(size - tail_bytes)
                fh.readline()  # discard partial leading line
            else:
                fh.seek(0)
        for idx, raw in enumerate(fh):
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            epoch_ms = int(obj.get("epoch_ms") or 0)
            if min_epoch_ms is not None and epoch_ms < min_epoch_ms:
                continue
            if max_epoch_ms is not None and epoch_ms > max_epoch_ms:
                continue
            rows.append((epoch_ms, source_rank, idx, obj))
    return rows


def _views():
    try:
        from scripts import dev_logs_views as _m
        return _m
    except ImportError:
        import dev_logs_views as _m  # type: ignore[no-redef]
        return _m


def load_merged_events(logs_dir: Path, extra_jsonl: list[Path] | None = None) -> list[dict[str, Any]]:
    """Load and merge shell.jsonl, engine.jsonl, and any extra JSONL logs ordered by epoch_ms."""
    rows = _read_jsonl(logs_dir / "shell.jsonl", 0) + _read_jsonl(logs_dir / "engine.jsonl", 1)
    for rank, extra_path in enumerate(extra_jsonl or [], start=2):
        rows.extend(_read_jsonl(extra_path, rank))
    rows.sort(key=lambda r: (r[0], r[1], r[2]))
    return [r[3] for r in rows]


def load_merged_events_window(
    logs_dir: Path,
    *,
    min_epoch_ms: int,
    max_epoch_ms: int,
    tail_bytes: int = 2 * 1024 * 1024,
) -> list[dict[str, Any]]:
    """Load cross-tier events within [min_epoch_ms, max_epoch_ms], reading tail chunk first."""
    shell_p = logs_dir / "shell.jsonl"
    engine_p = logs_dir / "engine.jsonl"

    def _load_one(path: Path, rank: int) -> list[tuple[int, int, int, dict[str, Any]]]:
        if not path.is_file():
            return []
        rows = _read_jsonl(path, rank, tail_bytes=tail_bytes, min_epoch_ms=min_epoch_ms, max_epoch_ms=max_epoch_ms)
        if not rows and path.stat().st_size > tail_bytes:
            rows = _read_jsonl(path, rank, tail_bytes=None, min_epoch_ms=min_epoch_ms, max_epoch_ms=max_epoch_ms)
        return rows

    merged = _load_one(shell_p, 0) + _load_one(engine_p, 1)
    merged.sort(key=lambda r: (r[0], r[1], r[2]))
    return [r[3] for r in merged]


def filter_events(
    events: list[dict[str, Any]],
    *,
    session_id: str | None = None,
    min_level: str | None = None,
    tiers: set[str] | None = None,
    subsystem: str | None = None,
    task_id: str | None = None,
    req_id: str | None = None,
    interaction_id: str | None = None,
    since_epoch_ms: int | None = None,
    grep: str | None = None,
) -> list[dict[str, Any]]:
    min_w = LEVEL_WEIGHTS.get((min_level or "").upper(), 0) if min_level else 0
    grep_l = grep.lower() if grep else None
    out: list[dict[str, Any]] = []
    for ev in events:
        if session_id and ev.get("session_id") != session_id:
            continue
        lvl = str(ev.get("level") or "INFO").upper()
        if LEVEL_WEIGHTS.get(lvl, 2) < min_w:
            continue
        if tiers and str(ev.get("tier") or "").lower() not in tiers:
            continue
        if subsystem and not str(ev.get("subsystem") or "").startswith(subsystem):
            continue
        if task_id:
            ev_tid = ev.get("task_id") or (ev.get("context") or {}).get("task_id") if isinstance(ev.get("context"), dict) else ev.get("task_id")
            if ev_tid != task_id:
                continue
        if req_id and ev.get("req_id") != req_id:
            continue
        if interaction_id:
            ev_ix = ev.get("interaction_id") or (ev.get("context") or {}).get("interaction_id") if isinstance(ev.get("context"), dict) else ev.get("interaction_id")
            if ev_ix != interaction_id:
                continue
        if since_epoch_ms is not None and int(ev.get("epoch_ms") or 0) < since_epoch_ms:
            continue
        if grep_l:
            hay = f"{ev.get('message', '')} {json.dumps(ev.get('error') or '')}".lower()
            if grep_l not in hay:
                continue
        out.append(ev)
    return out


def format_event_line(ev: dict[str, Any]) -> str:
    ts = str(ev.get("timestamp") or "")[-9:-1] if ev.get("timestamp") else "??:??:??"
    lvl = str(ev.get("level") or "INFO").upper()[:5].ljust(5)
    tier = str(ev.get("tier") or "?")
    sub = str(ev.get("subsystem") or "?")
    msg = str(ev.get("message") or "").replace("\n", " | ")
    tags: list[str] = []
    if ev.get("interaction_id"):
        tags.append(f"ix={ev['interaction_id']}")
    if ev.get("req_id"):
        tags.append(f"req={ev['req_id']}")
    if ev.get("task_id"):
        tags.append(f"task={ev['task_id']}")
    if ev.get("duration_ms") is not None:
        tags.append(f"{ev['duration_ms']}ms")
    tag_str = f" ({', '.join(tags)})" if tags else ""
    line = f"{ts} {lvl} [{tier}/{sub}]{tag_str} {msg}"
    err = ev.get("error")
    if isinstance(err, dict) and err.get("message"):
        line += f" :: {err.get('type', 'Error')}: {err['message']}"
    return line


def render_summary(events: list[dict[str, Any]], session_meta: dict[str, Any] | None, logs_dir: Path) -> str:
    lines: list[str] = [f"Logs Dir: {logs_dir}"]
    if session_meta:
        lines.append(
            f"Session:  {session_meta.get('session_id')} "
            f"(started={session_meta.get('started_at')}, pid={session_meta.get('pid')}, mode={session_meta.get('build_mode')})"
        )
    lines.append(f"Events:   {len(events)}")

    by_tier = collections.Counter(str(e.get("tier") or "unknown") for e in events)
    by_level = collections.Counter(str(e.get("level") or "INFO").upper() for e in events)
    if by_tier:
        lines.append("By Tier:  " + ", ".join(f"{k}={v}" for k, v in by_tier.most_common()))
    if by_level:
        lines.append("By Level: " + ", ".join(f"{k}={v}" for k, v in by_level.most_common()))

    errs = [e for e in events if LEVEL_WEIGHTS.get(str(e.get("level") or "").upper(), 2) >= 3]
    if errs:
        lines.append("\nRecent WARN/ERROR/FATAL:")
        for ev in errs[-10:]:
            lines.append("  " + format_event_line(ev))

    timed = [e for e in events if isinstance(e.get("duration_ms"), (int, float))]
    if timed:
        slowest = sorted(timed, key=lambda e: float(e["duration_ms"]), reverse=True)[:5]
        lines.append("\nSlowest Operations:")
        for ev in slowest:
            lines.append("  " + format_event_line(ev))

    extras: list[str] = []
    dl_dir = logs_dir / "downloads"
    if dl_dir.is_dir():
        dl_count = sum(1 for _ in dl_dir.glob("*.json"))
        if dl_count:
            extras.append(f"download_logs={dl_count} ({dl_dir})")
    nh_log = logs_dir / "native_host.log"
    if nh_log.is_file():
        extras.append(f"native_host.log={nh_log.stat().st_size}B")
    if extras:
        lines.append("\nAuxiliary Logs: " + ", ".join(extras))

    return "\n".join(lines)


def configure_utf8_stdio() -> None:
    """Reconfigure stdout/stderr to UTF-8 on Windows so emojis/non-ASCII never crash cp1252."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def render_explore_scorecard(events: list[dict[str, Any]], session_meta: dict[str, Any] | None, logs_dir: Path) -> str:
    """Summarize Explore-to-file outcomes and handoff telemetry invariant health."""
    explored = 0
    followed = 0
    completed = 0
    failed = 0
    quota_hits = 0
    template_hits = 0
    route_probes = 0
    outcomes_by_host: dict[str, dict[str, int]] = {}
    invariant_counts = {
        "clearance_not_reused_ua": 0,
        "stall_detected": 0,
        "vpn_off_direct_rotation": 0,
        "package_probe_on_needs_user": 0,
    }
    vpn_off_seen = False

    for ev in events:
        msg = str(ev.get("message") or "")
        ctx = ev.get("context") if isinstance(ev.get("context"), dict) else {}
        if "[VPN_OFF]" in msg:
            vpn_off_seen = True
        if "[EXPLORE_RANKED]" in msg:
            explored += 1
        elif "[FOLLOW_CAPTURE]" in msg:
            followed += 1
        elif "[TEMPLATE_MATCHED]" in msg:
            template_hits += 1
        elif "[ROUTE_PROBE_SUMMARY]" in msg:
            route_probes += 1
        elif "[EXPLORE_OUTCOME]" in msg:
            host = str(ctx.get("host") or "unknown")
            out = str(ctx.get("outcome") or "unknown")
            bucket = outcomes_by_host.setdefault(host, {"completed": 0, "failed": 0, "quota": 0})
            if out in bucket:
                bucket[out] += 1
        if "(complete) Download completed" in msg:
            completed += 1
        elif "(failure) Task failed" in msg:
            failed += 1
        elif "(quota_locked)" in msg:
            quota_hits += 1
        if "[CLEARANCE_NOT_REUSED]" in msg and "user_agent_mismatch" in msg:
            invariant_counts["clearance_not_reused_ua"] += 1
        if "[STALL DETECTED]" in msg:
            invariant_counts["stall_detected"] += 1
        if vpn_off_seen and "(route_rotation)" in msg and "to direct" in msg:
            invariant_counts["vpn_off_direct_rotation"] += 1
        if "[PACKAGE_PROBE_RELEASED]" in msg and "needs_user" in msg:
            invariant_counts["package_probe_on_needs_user"] += 1

    lines = [
        f"Explore-to-File Scorecard ({logs_dir})",
        f"Session:   {(session_meta or {}).get('session_id', 'unknown')}",
        f"Funnel:    explored={explored}, follow_captures={followed}, completed={completed}, failed={failed}, quota_locks={quota_hits}",
        f"Assist:    route_probes={route_probes}, template_matches={template_hits}",
        "Invariants:",
        f"  clearance_not_reused(ua_mismatch): {invariant_counts['clearance_not_reused_ua']}",
        f"  stall_detected_warnings:           {invariant_counts['stall_detected']}",
        f"  vpn_off_fake_direct_rotations:     {invariant_counts['vpn_off_direct_rotation']}",
        f"  sibling_released_on_needs_user:    {invariant_counts['package_probe_on_needs_user']}",
    ]
    if outcomes_by_host:
        lines.append("Outcomes by Host:")
        for host, counts in sorted(outcomes_by_host.items()):
            lines.append(f"  {host}: completed={counts['completed']}, failed={counts['failed']}, quota={counts['quota']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description="Query MossDL unified dev logs (shell.jsonl + engine.jsonl).")
    parser.add_argument("--dir", help="Override data_dir or logs directory.")
    parser.add_argument("--path", action="store_true", help="Print resolved logs directory and exit.")
    parser.add_argument("--session", default="current", help="Session ID, 'current' (default), or 'all'.")
    parser.add_argument("--errors", action="store_true", help="Shortcut for --min-level WARN.")
    parser.add_argument("--min-level", help="Minimum level: TRACE, DEBUG, INFO, WARN, ERROR, FATAL.")
    parser.add_argument("--tier", help="Comma-separated tiers (shell,control_plane,engine,ui,engine_stderr).")
    parser.add_argument("--subsystem", help="Subsystem prefix filter (e.g. shell:ipc, engine:rpc).")
    parser.add_argument("--task", help="Filter by task_id.")
    parser.add_argument("--req", help="Filter by req_id (e.g. ui-12).")
    parser.add_argument("--ix", help="Filter by interaction_id (e.g. ix-42).")
    parser.add_argument("--since", help="Only events within duration (e.g. 30s, 5m, 1h).")
    parser.add_argument("--grep", help="Case-insensitive substring match on message/error.")
    parser.add_argument("--last", type=int, default=50, help="Show last N matching events (0 = all).")
    parser.add_argument("--summary", action="store_true", help="Print compact summary instead of event lines.")
    parser.add_argument("--card", action="store_true", help="Print 1-screen FDB/Jepsen-style failure card.")
    parser.add_argument("--timeline", metavar="OUT_HTML", help="Write self-contained interactive HTML timeline to OUT_HTML.")
    parser.add_argument("--leaks", action="store_true", help="Audit paired resource open/close events for leaks.")
    parser.add_argument("--sql", metavar="QUERY", help="Run read-only SQL against in-memory `events` table.")
    parser.add_argument("--extra", action="append", default=[], help="Extra JSONL file to merge (e.g. server.jsonl).")
    parser.add_argument("--include-global", action="store_true", help="With --task, broadcast global/nemesis events into the slice.")
    parser.add_argument("--explore-scorecard", action="store_true", help="Print Explore-to-file outcome & invariant health scorecard.")
    parser.add_argument("--json", action="store_true", help="Output raw JSONL.")
    args = parser.parse_args(argv)

    logs_dir = resolve_logs_dir(args.dir)
    if args.path:
        print(logs_dir)
        return 0

    session_meta = load_session_meta(logs_dir)
    extra_paths = [Path(p) for p in (args.extra or [])]
    events = load_merged_events(logs_dir, extra_jsonl=extra_paths)

    session_filter: str | None = None
    if args.session == "current" and session_meta and not extra_paths:
        session_filter = session_meta.get("session_id")
    elif args.session not in ("current", "all"):
        session_filter = args.session

    min_level = "WARN" if args.errors else args.min_level
    tiers = {t.strip().lower() for t in args.tier.split(",") if t.strip()} if args.tier else None
    since_ms = int((time.time() - parse_duration_seconds(args.since)) * 1000) if args.since else None

    if args.task and args.include_global:
        events = _views().slice_task_with_global(events, args.task)
        task_filter = None
    else:
        task_filter = args.task

    filtered = filter_events(
        events,
        session_id=session_filter,
        min_level=min_level,
        tiers=tiers,
        subsystem=args.subsystem,
        task_id=task_filter,
        req_id=args.req,
        interaction_id=args.ix,
        since_epoch_ms=since_ms,
        grep=args.grep,
    )

    if args.card:
        print(_views().render_failure_card(filtered, session_meta, logs_dir))
        return 0

    if args.timeline:
        out_path = Path(args.timeline)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(_views().render_timeline_html(filtered, title=f"MossDL Timeline ({logs_dir.name})"), encoding="utf-8")
        print(f"Wrote timeline ({len(filtered)} events) to {out_path}")
        return 0

    if args.leaks:
        report = _views().check_resource_leaks(filtered)
        print(json.dumps(report, indent=2))
        return 1 if (report["leaked"] or report["double_close"]) else 0

    if args.sql:
        cols, rows = _views().query_events_sql(filtered, args.sql)
        if args.json:
            print(json.dumps([dict(zip(cols, r)) for r in rows], indent=2))
        else:
            if cols:
                print("\t".join(cols))
            for r in rows:
                print("\t".join("" if v is None else str(v) for v in r))
        return 0

    if args.explore_scorecard:
        print(render_explore_scorecard(filtered, session_meta, logs_dir))
        return 0

    if args.summary:
        print(render_summary(filtered, session_meta, logs_dir))
        return 0

    if args.last > 0 and len(filtered) > args.last:
        filtered = filtered[-args.last:]

    if args.json:
        for ev in filtered:
            print(json.dumps(ev, separators=(",", ":")))
    else:
        for ev in filtered:
            print(format_event_line(ev))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

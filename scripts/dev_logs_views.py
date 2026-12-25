"""Rich diagnostic views for MossDL unified dev logs (stdlib only).

Provides:
- Failure card (FDB joshua.py + Jepsen bank.clj grouped error rollups)
- Single-file interactive HTML timeline (Jepsen timeline.clj + draw-fewer-on-top scatter)
- Task slicing with global nemesis/system broadcast (Jepsen independent/subhistories)
- Resource open/close leak auditor (curl memanalyzer.pm)
- In-memory SQLite query view (SQLite test_osinst.c vfslog)
"""

from __future__ import annotations

import collections
import html
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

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

_UUID_OR_HEX_RE = re.compile(r"\b[0-9a-fA-F]{8,}\b|\b\d{4,}\b")
_OPEN_OPS = {"open", "create", "acquire", "start_ctx", "alloc"}
_CLOSE_OPS = {"close", "remove", "unlink", "rename", "release", "close_ctx", "free"}


def _event_task_id(ev: dict[str, Any]) -> str | None:
    tid = ev.get("task_id")
    if tid:
        return str(tid)
    ctx = ev.get("context")
    if isinstance(ctx, dict) and ctx.get("task_id"):
        return str(ctx["task_id"])
    return None


def _is_injected_fault(ev: dict[str, Any]) -> bool:
    if ev.get("injected_fault") is True:
        return True
    ctx = ev.get("context")
    return isinstance(ctx, dict) and bool(ctx.get("injected_fault"))


def slice_task_with_global(events: list[dict[str, Any]], task_id: str) -> list[dict[str, Any]]:
    """Return events for `task_id` plus unkeyed global/nemesis/server events (Jepsen broadcast)."""
    out: list[dict[str, Any]] = []
    for ev in events:
        tid = _event_task_id(ev)
        if tid is None or tid == task_id:
            out.append(ev)
    return out


def _normalize_sig(msg: str) -> str:
    compact = " ".join(msg.split())
    return _UUID_OR_HEX_RE.sub("<N>", compact)[:140]


def render_failure_card(
    events: list[dict[str, Any]],
    session_meta: dict[str, Any] | None,
    logs_dir: Path,
    *,
    repro_cmd: str | None = None,
) -> str:
    """Single-screen FDB/Jepsen-style failure card with grouped errors and stall pointer."""
    lines: list[str] = ["=== MOSSDL FAILURE CARD ===", f"Logs Dir:   {logs_dir}"]
    if session_meta:
        lines.append(
            f"Session:    {session_meta.get('session_id')} "
            f"(pid={session_meta.get('pid')}, mode={session_meta.get('build_mode')})"
        )
    if not events:
        lines.append("Events:     0 (empty trace)")
        return "\n".join(lines)

    first_ms = int(events[0].get("epoch_ms") or 0)
    last_ms = int(events[-1].get("epoch_ms") or 0)
    span_ms = max(0, last_ms - first_ms)
    last_ev = events[-1]
    lines.append(f"Events:     {len(events)} spanning {span_ms} ms")
    lines.append(
        f"LastTrace:  +{last_ms - first_ms}ms [{last_ev.get('tier', '?')}/{last_ev.get('subsystem', '?')}] "
        f"{str(last_ev.get('message') or '')[:140]}"
    )

    real_errors: list[dict[str, Any]] = []
    injected_count = 0
    marks: collections.Counter[str] = collections.Counter()
    grouped: dict[tuple[str, str, str], dict[str, Any]] = {}

    for ev in events:
        lvl = str(ev.get("level") or "INFO").upper()
        sub = str(ev.get("subsystem") or "?")
        msg = str(ev.get("message") or "")
        ctx = ev.get("context") if isinstance(ev.get("context"), dict) else {}
        if ctx.get("mark"):
            marks[str(ctx["mark"])] += 1
        elif "[MARK:" in msg:
            m = re.search(r"\[MARK:([^\]]+)\]", msg)
            if m:
                marks[m.group(1)] += 1
        if LEVEL_WEIGHTS.get(lvl, 2) < 3:
            continue
        if _is_injected_fault(ev):
            injected_count += 1
            continue
        if LEVEL_WEIGHTS.get(lvl, 2) >= 4:
            real_errors.append(ev)
        key = (lvl, sub, _normalize_sig(msg))
        rel_ms = int(ev.get("epoch_ms") or first_ms) - first_ms
        dur = float(ev["duration_ms"]) if isinstance(ev.get("duration_ms"), (int, float)) else 0.0
        entry = grouped.get(key)
        if entry is None:
            grouped[key] = {
                "count": 1,
                "first_ms": rel_ms,
                "last_ms": rel_ms,
                "worst_dur": dur,
                "sample": msg[:140],
                "err": ev.get("error"),
            }
        else:
            entry["count"] += 1
            entry["last_ms"] = rel_ms
            if dur > entry["worst_dur"]:
                entry["worst_dur"] = dur

    if real_errors:
        first_err = real_errors[0]
        err_obj = first_err.get("error")
        err_detail = f" :: {err_obj.get('message')}" if isinstance(err_obj, dict) and err_obj.get("message") else ""
        lines.append(
            f"FailReason: [{first_err.get('tier', '?')}/{first_err.get('subsystem', '?')}] "
            f"{str(first_err.get('message') or '')[:140]}{err_detail}"
        )
    else:
        lines.append("FailReason: <none (no ERROR/FATAL events)>")

    if injected_count:
        lines.append(f"Injected:   {injected_count} expected/injected fault event(s) filtered")
    if repro_cmd:
        lines.append(f"ReproCmd:   {repro_cmd}")

    if grouped:
        lines.append("\nGrouped WARN/ERROR (count | first -> last | sample):")
        ranked = sorted(
            grouped.items(),
            key=lambda kv: (-LEVEL_WEIGHTS.get(kv[0][0], 3), -kv[1]["count"], kv[1]["first_ms"]),
        )
        for (lvl, sub, _sig), info in ranked[:12]:
            dur_s = f" worst={info['worst_dur']:.0f}ms" if info["worst_dur"] > 0 else ""
            lines.append(
                f"  {lvl[:5]:<5} x{info['count']:<4} +{info['first_ms']}ms..+{info['last_ms']}ms"
                f"{dur_s} [{sub}] {info['sample']}"
            )

    if marks:
        lines.append("\nMarks/Probes Hit: " + ", ".join(f"{k}={v}" for k, v in marks.most_common(12)))

    leaks = check_resource_leaks(events)
    if leaks["leaked"] or leaks["double_close"]:
        lines.append(
            f"\nResource Audit: leaked={len(leaks['leaked'])}, double_close={len(leaks['double_close'])}"
        )
    return "\n".join(lines)


def check_resource_leaks(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Replay structured resource open/close pairs to detect leaked handles/temp files."""
    active: dict[tuple[str, str], dict[str, Any]] = {}
    double_close: list[dict[str, Any]] = []
    total_opens = 0
    total_closes = 0

    for idx, ev in enumerate(events):
        ctx = ev.get("context")
        if not isinstance(ctx, dict):
            continue
        op = str(ctx.get("resource_op") or "").lower()
        if op not in _OPEN_OPS and op not in _CLOSE_OPS:
            continue
        kind = str(ctx.get("resource_kind") or ev.get("subsystem") or "resource")
        rid = str(ctx.get("resource_id") or ctx.get("path") or "")
        if not rid:
            continue
        key = (kind, rid)
        if op in _OPEN_OPS:
            total_opens += 1
            active[key] = {"idx": idx, "kind": kind, "id": rid, "epoch_ms": ev.get("epoch_ms"), "message": ev.get("message")}
        else:
            total_closes += 1
            if key in active:
                del active[key]
            else:
                double_close.append({"idx": idx, "kind": kind, "id": rid, "epoch_ms": ev.get("epoch_ms"), "op": op})

    return {
        "total_opens": total_opens,
        "total_closes": total_closes,
        "leaked": list(active.values()),
        "double_close": double_close,
    }


def _lane_for(ev: dict[str, Any]) -> str:
    tier = str(ev.get("tier") or "unknown").lower()
    sub = str(ev.get("subsystem") or "").lower()
    if tier in {"nemesis", "chaos"} or "nemesis" in sub:
        return "nemesis"
    if tier == "server" or sub.startswith("gauntlet:server"):
        return "server"
    if "explore" in sub or "browser" in sub or "clearcote" in sub or "solver" in sub:
        return "explore"
    if "archive" in sub:
        return "archive"
    if "transfer" in sub or "rust_session" in sub or "direct_transfer" in sub:
        return "transfer-core"
    if tier in {"control_plane", "shell"}:
        return "rust-cp"
    return tier or "engine"


def _event_kind(ev: dict[str, Any]) -> str:
    lane = _lane_for(ev)
    if lane == "nemesis":
        return "nemesis"
    lvl = str(ev.get("level") or "INFO").upper()
    msg = str(ev.get("message") or "").lower()
    if _is_injected_fault(ev):
        return "injected"
    if LEVEL_WEIGHTS.get(lvl, 2) >= 4:
        return "error"
    if "timeout" in msg or "indeterminate" in msg or "stalled" in msg or "stopped before answering" in msg:
        return "info_tail"
    if LEVEL_WEIGHTS.get(lvl, 2) == 3:
        return "warn"
    if "completed" in msg or "verified" in msg:
        return "ok"
    return "info"


def render_timeline_html(
    events: list[dict[str, Any]],
    *,
    title: str = "MossDL Unified Timeline",
    max_events: int = 4000,
) -> str:
    """Render a self-contained Jepsen-style HTML timeline + draw-fewer-on-top SVG scatter."""
    truncated = len(events) > max_events
    shown = events[:max_events]
    first_ms = int(shown[0].get("epoch_ms") or 0) if shown else 0
    last_ms = int(shown[-1].get("epoch_ms") or first_ms) if shown else first_ms
    span_ms = max(1, last_ms - first_ms)

    lanes: list[str] = []
    for ev in shown:
        lane = _lane_for(ev)
        if lane not in lanes:
            lanes.append(lane)
    if not lanes:
        lanes = ["empty"]

    # Draw-fewer-on-top SVG scatter (Jepsen plot.clj)
    svg_w, svg_h = 960, 74
    dots_by_kind: dict[str, list[tuple[float, float, str]]] = collections.defaultdict(list)
    kind_colors = {
        "info": "#64748b",
        "ok": "#16a34a",
        "injected": "#0ea5e9",
        "warn": "#d97706",
        "info_tail": "#f59e0b",
        "nemesis": "#9333ea",
        "error": "#dc2626",
    }
    lane_idx = {lane: i for i, lane in enumerate(lanes)}
    for i, ev in enumerate(shown):
        rel = int(ev.get("epoch_ms") or first_ms) - first_ms
        x = 12.0 + (rel / span_ms) * (svg_w - 24.0)
        y = 12.0 + ((lane_idx[_lane_for(ev)] + 0.5) / max(1, len(lanes))) * (svg_h - 24.0)
        kind = _event_kind(ev)
        dots_by_kind[kind].append((x, y, f"#{i} +{rel}ms [{_lane_for(ev)}] {str(ev.get('message') or '')[:80]}"))

    # Render largest sets first so rare errors/nemesis always paint on top.
    svg_circles: list[str] = []
    for kind, pts in sorted(dots_by_kind.items(), key=lambda kv: -len(kv[1])):
        color = kind_colors.get(kind, "#64748b")
        r = 3.5 if kind in {"error", "nemesis", "info_tail"} else 2.2
        for x, y, tip in pts:
            svg_circles.append(
                f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" fill="{color}" fill-opacity="0.85">'
                f"<title>{html.escape(tip)}</title></circle>"
            )

    col_w = max(180, min(260, 1280 // max(1, len(lanes))))
    row_h = 26
    total_h = max(120, (len(shown) + 2) * row_h)
    headers_html = "".join(
        f'<div class="col-hdr" style="left:{i * col_w}px;width:{col_w - 6}px">{html.escape(lane)}</div>'
        for i, lane in enumerate(lanes)
    )

    ops_html: list[str] = []
    for i, ev in enumerate(shown):
        lane = _lane_for(ev)
        kind = _event_kind(ev)
        col = lane_idx[lane]
        rel = int(ev.get("epoch_ms") or first_ms) - first_ms
        top = i * row_h
        # Indeterminate/timeout events stretch downward (Jepsen timeline.clj semantics).
        height = (total_h - top - 8) if kind == "info_tail" else (row_h - 4)
        label = f"+{rel}ms {str(ev.get('message') or '')[:44]}"
        tip_obj = {
            "idx": i,
            "rel_ms": rel,
            "level": ev.get("level"),
            "tier": ev.get("tier"),
            "subsystem": ev.get("subsystem"),
            "task_id": _event_task_id(ev),
            "req_id": ev.get("req_id"),
            "duration_ms": ev.get("duration_ms"),
            "message": ev.get("message"),
            "error": ev.get("error"),
            "context": ev.get("context"),
        }
        tip = html.escape(json.dumps(tip_obj, indent=2, default=str))
        ops_html.append(
            f'<a id="e{i}" href="#e{i}" class="op {kind}" '
            f'style="left:{col * col_w}px;top:{top}px;width:{col_w - 8}px;height:{height}px" '
            f'title="{tip}">{html.escape(label)}</a>'
        )

    banner = (
        f'<div class="banner">Showing first {max_events} of {len(events)} events (truncated).</div>'
        if truncated
        else ""
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>{html.escape(title)}</title>
<style>
body{{font-family:ui-monospace,Consolas,monospace;margin:16px;background:#0f172a;color:#e2e8f0}}
h1{{font-size:16px;margin:0 0 8px}} .meta{{font-size:12px;color:#94a3b8;margin-bottom:10px}}
.banner{{background:#7c2d12;color:#fed7aa;padding:6px 10px;border-radius:4px;margin-bottom:10px;font-size:12px}}
.scatter{{background:#1e293b;border:1px solid #334155;border-radius:6px;margin-bottom:12px;display:block}}
.hdr-row{{position:sticky;top:0;z-index:20;height:28px;background:#0f172a}}
.col-hdr{{position:absolute;top:0;background:#1e293b;border:1px solid #334155;padding:4px 6px;font-size:12px;font-weight:700;text-align:center;box-sizing:border-box}}
.grid{{position:relative;width:{len(lanes) * col_w}px;height:{total_h}px;margin-top:6px}}
.op{{position:absolute;display:block;overflow:hidden;white-space:nowrap;text-overflow:ellipsis;font-size:11px;line-height:20px;padding:0 5px;border-radius:3px;text-decoration:none;color:#0f172a;box-sizing:border-box;border:1px solid rgba(15,23,42,.35)}}
.op:target{{outline:2px solid #f8fafc;z-index:15}}
.op.info{{background:#cbd5e1}} .op.ok{{background:#86efac}} .op.injected{{background:#7dd3fc}}
.op.warn{{background:#fde68a}} .op.info_tail{{background:rgba(245,158,11,.28);color:#fef3c7;border:1px dashed #f59e0b;z-index:1}}
.op.nemesis{{background:#d8b4fe}} .op.error{{background:#fca5a5;font-weight:700;z-index:10}}
</style></head><body>
<h1>{html.escape(title)}</h1>
<div class="meta">Events: {len(events)} | Span: {span_ms} ms | Lanes: {html.escape(', '.join(lanes))}</div>
{banner}
<svg class="scatter" width="{svg_w}" height="{svg_h}" viewBox="0 0 {svg_w} {svg_h}">{''.join(svg_circles)}</svg>
<div class="hdr-row" style="width:{len(lanes) * col_w}px">{headers_html}</div>
<div class="grid">{''.join(ops_html)}</div>
</body></html>
"""


def query_events_sql(events: list[dict[str, Any]], query: str) -> tuple[list[str], list[tuple[Any, ...]]]:
    """Load merged events into an in-memory SQLite table and execute `query`."""
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute(
            """CREATE TABLE events (
                idx INTEGER PRIMARY KEY,
                epoch_ms INTEGER,
                timestamp TEXT,
                level TEXT,
                tier TEXT,
                subsystem TEXT,
                message TEXT,
                session_id TEXT,
                req_id TEXT,
                task_id TEXT,
                duration_ms REAL,
                injected_fault INTEGER,
                context_json TEXT,
                error_json TEXT
            )"""
        )
        rows = [
            (
                idx,
                int(ev.get("epoch_ms") or 0),
                str(ev.get("timestamp") or ""),
                str(ev.get("level") or "INFO").upper(),
                str(ev.get("tier") or ""),
                str(ev.get("subsystem") or ""),
                str(ev.get("message") or ""),
                str(ev.get("session_id") or ""),
                ev.get("req_id"),
                _event_task_id(ev),
                float(ev["duration_ms"]) if isinstance(ev.get("duration_ms"), (int, float)) else None,
                1 if _is_injected_fault(ev) else 0,
                json.dumps(ev.get("context"), separators=(",", ":")) if ev.get("context") is not None else None,
                json.dumps(ev.get("error"), separators=(",", ":")) if ev.get("error") is not None else None,
            )
            for idx, ev in enumerate(events)
        ]
        conn.executemany(
            "INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
        cur = conn.execute(query)
        cols = [d[0] for d in (cur.description or [])]
        return cols, cur.fetchall()
    finally:
        conn.close()

"""LiveWire 6-bucket bottleneck classifier, causal waterfall renderer, and leaderboard.

Zero external dependencies (Python stdlib only).
"""

from __future__ import annotations

import collections
from typing import Any

BUCKETS = (
    "PYTHON_LAZY_WAKE",
    "IPC_REDUNDANT_OR_FAT",
    "SQLITE_OR_IO_WAIT",
    "LAYOUT_OR_GLASS_JANK",
    "NETWORK_OR_PROVIDER",
    "REACT_RENDER_STORM",
)


def event_ix(ev: dict[str, Any]) -> str | None:
    ix = ev.get("interaction_id")
    if isinstance(ix, str) and ix:
        return ix
    ctx = ev.get("context")
    if isinstance(ctx, dict):
        raw = ctx.get("interaction_id")
        if isinstance(raw, str) and raw:
            return raw
    return None


def classify_interaction(events: list[dict[str, Any]]) -> str:
    """Attribute a slow interaction's spans to one of the 6 root-cause buckets."""
    has_python_wake = False
    has_redundant_ipc = False
    has_slow_sqlite = False
    has_jank = False
    has_react = False
    has_network = False
    ipc_count = 0

    for ev in events:
        sub = str(ev.get("subsystem") or "").lower()
        msg = str(ev.get("message") or "").lower()
        ctx = ev.get("context") if isinstance(ev.get("context"), dict) else {}
        dur = float(ev.get("duration_ms") or 0.0)

        if (ctx.get("python_woke") is True and dur >= 50.0) or sub == "cp:escalate":
            has_python_wake = True
        if sub in ("ui:ipc_redundant", "ui:ipc_fat") or ctx.get("bucket") == "IPC_REDUNDANT_OR_FAT":
            has_redundant_ipc = True
        if sub == "shell:ipc":
            ipc_count += 1
        if (
            sub in ("cp:sqlite", "cp:disk", "engine:storage")
            or (any(k in sub or k in msg for k in ("sqlite", "store", "db", "disk", "fsync")) and dur >= 10.0)
        ) and dur >= 5.0:
            has_slow_sqlite = True
        if sub in ("ui:react_commit",) or ctx.get("bucket") == "REACT_RENDER_STORM":
            has_react = True
        if sub in ("ui:jank", "ui:cls") or ctx.get("bucket") == "LAYOUT_OR_GLASS_JANK":
            has_jank = True
        if any(k in sub for k in ("provider", "network", "probe", "solver", "http", "explore", "direct:")):
            has_network = True

    if has_python_wake:
        return "PYTHON_LAZY_WAKE"
    if has_redundant_ipc or ipc_count >= 4:
        return "IPC_REDUNDANT_OR_FAT"
    if has_slow_sqlite:
        return "SQLITE_OR_IO_WAIT"
    if has_react:
        return "REACT_RENDER_STORM"
    if has_jank:
        return "LAYOUT_OR_GLASS_JANK"
    if has_network:
        return "NETWORK_OR_PROVIDER"
    return "REACT_RENDER_STORM"


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(round((len(sorted_vals) - 1) * pct))))
    return sorted_vals[idx]


def render_waterfall(ix_id: str, events: list[dict[str, Any]]) -> str:
    """Render an ASCII causal flame-waterfall for a single interaction_id."""
    matched = [e for e in events if event_ix(e) == ix_id]
    if not matched:
        return f"No events found for {ix_id}"

    matched.sort(key=lambda e: (int(e.get("epoch_ms") or 0), int(e.get("id") or 0)))
    t0 = int(matched[0].get("epoch_ms") or 0)

    root = next((e for e in matched if e.get("subsystem") == "ui:interaction"), matched[0])
    inp_ms = float(root.get("duration_ms") or 0.0)
    max_dur = max((float(e.get("duration_ms") or 0.0) for e in matched), default=inp_ms)
    total_ms = max(inp_ms, max_dur)
    bucket = classify_interaction(matched) if total_ms >= 50.0 else "FAST"
    flag = f"  SLOW [{bucket}]" if total_ms >= 50.0 else "  OK"

    lines = [f"{ix_id}  {root.get('message', '')}  TOTAL: {total_ms:.1f}ms (INP: {inp_ms:.1f}ms){flag}"]
    for i, ev in enumerate(matched):
        rel = max(0, int(ev.get("epoch_ms") or t0) - t0)
        branch = "`-" if i == len(matched) - 1 else "|-"
        tier = str(ev.get("tier") or "?")
        sub = str(ev.get("subsystem") or "?")
        dur = ev.get("duration_ms")
        dur_str = f" ({float(dur):.1f}ms)" if isinstance(dur, (int, float)) else ""
        req = f" req={ev['req_id']}" if ev.get("req_id") else ""
        ctx = ev.get("context") if isinstance(ev.get("context"), dict) else {}
        extra = " [WOKE PYTHON!]" if ctx.get("python_woke") else ""
        lines.append(f"{branch} +{rel:>4}ms [{tier}/{sub}]{req} {ev.get('message', '')}{dur_str}{extra}")
    return "\n".join(lines)


def build_leaderboard(events: list[dict[str, Any]], top_n: int = 15) -> list[dict[str, Any]]:
    """Aggregate interaction latency by target and rank by total wasted user time."""
    by_ix: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for ev in events:
        ix = event_ix(ev)
        if ix:
            by_ix[ix].append(ev)

    groups: dict[str, list[tuple[float, str]]] = collections.defaultdict(list)
    for ix, spans in by_ix.items():
        root = next((e for e in spans if e.get("subsystem") == "ui:interaction"), None)
        if not root:
            continue
        label = str(root.get("message") or "unknown")
        inp = float(root.get("duration_ms") or 0.0)
        ui_spans = [
            float(e.get("duration_ms") or 0.0)
            for e in spans
            if str(e.get("subsystem") or "").startswith("ui:") or str(e.get("subsystem") or "") in ("cp:escalate", "cp:sqlite")
        ]
        max_span = max(ui_spans, default=inp)
        dur = max(inp, max_span)
        bucket = classify_interaction(spans) if dur >= 50.0 else "FAST"
        groups[label].append((dur, bucket))

    rows: list[dict[str, Any]] = []
    for label, samples in groups.items():
        durs = sorted(d for d, _ in samples)
        buckets = collections.Counter(b for _, b in samples if b != "FAST")
        top_bucket = buckets.most_common(1)[0][0] if buckets else "FAST"
        p50 = _percentile(durs, 0.50)
        p95 = _percentile(durs, 0.95)
        rows.append({
            "target": label,
            "count": len(durs),
            "p50_ms": round(p50, 1),
            "p95_ms": round(p95, 1),
            "max_ms": round(durs[-1], 1),
            "wasted_ms": round(len(durs) * p95, 1),
            "bucket": top_bucket,
        })

    rows.sort(key=lambda r: (r["wasted_ms"], r["p95_ms"]), reverse=True)
    return rows[:top_n]


def format_leaderboard(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "No UI interactions recorded yet. Click around the dev app to populate LiveWire!"
    header = f"{'TARGET':<40} {'CNT':>4} {'P50':>7} {'P95':>7} {'MAX':>7} {'BUCKET'}"
    lines = [header, "-" * len(header)]
    for r in rows:
        target = r["target"][:39]
        lines.append(
            f"{target:<40} {r['count']:>4} {r['p50_ms']:>6.1f}m {r['p95_ms']:>6.1f}m {r['max_ms']:>6.1f}m {r['bucket']}"
        )
    return "\n".join(lines)

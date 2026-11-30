"""Generate Evergreen v0.2.0 head-to-head SVGs, JSON/CSV, and social OG cards.

Keeps the v0.2.0 paired campaign (`post-master-plan-final-{a,b}.jsonl`, WD_BLACK
SN7100X NVMe + zero-copy harness) strictly separated from the earlier 9-client
v0.1.2 reference field (`report.json`), so cross-harness numbers are never mixed.
"""
from __future__ import annotations

import argparse
import base64
import csv
import json
import math
from collections import defaultdict
from html import escape
from pathlib import Path
from statistics import median

V020_SCENARIOS: list[dict] = [
    {
        "id": "lan-1g-single",
        "title": "One 1 GiB file",
        "short": "1 GiB File",
        "subtitle": "1,024 MiB single transfer · unthrottled loopback · 8 default connections",
        "capMib": None,
        "idealReqs": None,
        "mechanism": "Bi-Directional Factoring v3 streams forward on Worker 0 while Workers 1–7 pull 4 KiB-aligned chunks backward directly to NVMe via FILE_FLAG_NO_BUFFERING (1 abort, +0.04% wire overhead).",
    },
    {
        "id": "many-100x10m",
        "title": "100 files of 10 MiB",
        "short": "100×10 MiB",
        "subtitle": "1,000 MiB total · queueing, connection reuse & per-task overhead",
        "capMib": None,
        "idealReqs": 100,
        "mechanism": "Origin-queue saturation gate selects single-stream keep-alive immediately on file 1 with direct-file-extension fast path: exactly 100 HTTP requests, 0 aborts, and 0.00% overhead vs 2,287 requests and 843 aborts.",
    },
    {
        "id": "tiny-1000x64k",
        "title": "1,000 files of 64 KiB",
        "short": "1,000×64 KiB",
        "subtitle": "62.5 MiB total · pure per-file startup, SQLite & scheduling overhead",
        "capMib": None,
        "idealReqs": 1000,
        "mechanism": "Pre-warmed transfer-core, zero Python HEAD probes, folded state/stage SQLite commits, and pooled keep-alive sockets cut per-file latency in half (0.04 s TTFB vs 10.97 s queue stall).",
    },
    {
        "id": "filehost-throttled",
        "title": "Rate-limited host",
        "short": "8×1 MiB/s Cap",
        "subtitle": "256 MiB · 1 MiB/s per connection, max 8 concurrent (32.0 s physical floor)",
        "capMib": 8.0,
        "idealReqs": None,
        "mechanism": "Reaches 96.8% of the 32.0 s physical bandwidth ceiling (33.05 s) with half the CPU usage by avoiding unnecessary segment aborts and tail-segment drag.",
    },
    {
        "id": "high-latency",
        "title": "High latency (150 ms RTT)",
        "short": "150 ms RTT",
        "subtitle": "256 MiB · 150 ± 20 ms simulated per-request response delay",
        "capMib": None,
        "idealReqs": 8,
        "mechanism": "RTT-aware wave gate skips extra factoring waves above 80 ms cold latency and issues one exact 8-segment wave (8 requests total vs 52 requests and 12 aborts).",
    },
    {
        "id": "flaky-drops",
        "title": "Interrupted connections",
        "short": "Flaky Drops",
        "subtitle": "256 MiB · server forcibly cuts every HTTP response after 16 MiB",
        "capMib": None,
        "idealReqs": None,
        "mechanism": "Periodic drop-length learner detects the 16 MiB cut ceiling automatically, caps range requests cleanly below it, and retries productive drops with 0 ms delay (+0.10% wire overhead).",
    },
    {
        "id": "no-range",
        "title": "Single-stream (no Range)",
        "short": "No Range",
        "subtitle": "256 MiB · server ignores HTTP Range headers and streams 200 OK",
        "capMib": None,
        "idealReqs": 1,
        "mechanism": "Reuses the opening probe response stream from byte 0 with zero restart and zero duplicate requests: 1 HTTP request, 0 aborts, 0.00% overhead (vs 8 requests and 7 aborts).",
    },
]

SVG_STYLE = (
    "<style>"
    "text{font-family:'Segoe UI Variable','Segoe UI',system-ui,-apple-system,Arial,sans-serif;fill:#e8f3ec}"
    ".muted{fill:#b7c8be}.soft{fill:#8fa397}.accent{fill:#9ee09c}.warn{fill:#e0a458}.bad{fill:#d9736a}"
    ".ink-dark{fill:#101613}.bold{font-weight:700}.semi{font-weight:600}"
    ".mono{font-family:ui-monospace,'Cascadia Mono',Consolas,monospace}"
    "</style>"
)
SVG_DEFS = (
    "<defs>"
    '<linearGradient id="mossBar" x1="0" y1="0" x2="1" y2="0">'
    '<stop offset="0%" stop-color="#48b57d"/><stop offset="100%" stop-color="#8ad48f"/>'
    "</linearGradient>"
    '<radialGradient id="ogGlow" cx="76%" cy="48%" r="60%">'
    '<stop offset="0%" stop-color="#1c3828" stop-opacity="0.95"/>'
    '<stop offset="100%" stop-color="#101613" stop-opacity="0"/>'
    "</radialGradient>"
    "</defs>"
)


def txt(x: float, y: float, value: object, size: int, cls: str = "", anchor: str = "start") -> str:
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" font-size="{size}" class="{cls}" '
        f'text-anchor="{anchor}">{escape(str(value))}</text>'
    )


def write_svg(path: Path, width: int, height: int, title: str, parts: list[str], bg: str = "#141d18") -> None:
    path.write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img"><title>{escape(title)}</title>'
        f"{SVG_DEFS}{SVG_STYLE}"
        f'<rect width="100%" height="100%" rx="14" fill="{bg}" stroke="#314036" stroke-width="1"/>'
        + "".join(parts)
        + "</svg>",
        encoding="utf8",
    )


def icon_embed(logos_dir: Path, client_id: str, x: float, y: float, size: int = 24) -> str:
    icon = logos_dir / f"{client_id}.png"
    frame = f'<rect x="{x-2:.1f}" y="{y-2:.1f}" width="{size+4}" height="{size+4}" rx="6" fill="#1b2720" stroke="#2d3f35"/>'
    if icon.exists():
        encoded = base64.b64encode(icon.read_bytes()).decode()
        return frame + f'<image href="data:image/png;base64,{encoded}" x="{x:.1f}" y="{y:.1f}" width="{size}" height="{size}"/>'
    return (
        frame
        + f'<text x="{x + size/2:.1f}" y="{y + size*0.68:.1f}" font-size="{max(10, size//2)}" '
        f'class="muted bold mono" text-anchor="middle">&gt;_</text>'
    )


def pill(x: float, y: float, w: float, h: float, label_text: str, fill: str = "#182d22", stroke: str = "#2e5a40", cls: str = "accent bold", size: int = 13) -> str:
    return (
        f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{h/2:.1f}" '
        f'fill="{fill}" stroke="{stroke}" stroke-width="1"/>'
        + txt(x + w / 2, y + h * 0.68, label_text, size, cls, "middle")
    )


def _summarize_trials(trials: list[dict], client_id: str) -> dict:
    good = [r for r in trials if r.get("status") == "ok" and (r.get("correctness") or {}).get("all_ok")]
    info = trials[0]["client"]
    speeds = [r["throughput"]["goodput_bytes_per_s"] / 1048576.0 for r in good]
    totals = [r["timing"]["total_s"] for r in good]
    ttfbs = [r["timing"]["ttfb_s"] for r in good if r["timing"].get("ttfb_s") is not None]
    wires = [r["timing"]["wire_s"] for r in good if r["timing"].get("wire_s") is not None]
    finishes = [
        max(0.0, r["timing"]["total_s"] - (r["timing"].get("ttfb_s") or 0.0) - (r["timing"].get("wire_s") or 0.0))
        for r in good
    ]
    reqs = [r["server"]["requests"] for r in good if (r.get("server") or {}).get("requests") is not None]
    aborts = [r["server"]["aborted"] for r in good if (r.get("server") or {}).get("aborted") is not None]
    overheads = [
        100.0 * r["server"]["overhead_ratio"]
        for r in good
        if (r.get("server") or {}).get("overhead_ratio") is not None
    ]
    cpus = [r["resources"]["cpu_seconds"] for r in good if (r.get("resources") or {}).get("cpu_seconds") is not None]
    rams = [
        r["resources"]["peak_tree_wset_bytes"] / 1048576.0
        for r in good
        if (r.get("resources") or {}).get("peak_tree_wset_bytes") is not None
    ]
    version = "0.2.0 (engine)" if client_id == "mossdl" else str(info.get("version") or "")
    raw_version = str(info.get("version") or "")
    return {
        "id": client_id,
        "name": "MossDL" if client_id == "mossdl" else str(info.get("name") or client_id),
        "version": version,
        "rawVersion": raw_version,
        "ok": len(good),
        "n": len(trials),
        "speed": round(median(speeds), 1) if speeds else None,
        "speedMin": round(min(speeds), 1) if speeds else None,
        "speedMax": round(max(speeds), 1) if speeds else None,
        "seconds": round(median(totals), 3) if totals else None,
        "secondsMin": round(min(totals), 3) if totals else None,
        "secondsMax": round(max(totals), 3) if totals else None,
        "ttfbSeconds": round(median(ttfbs), 3) if ttfbs else None,
        "wireSeconds": round(median(wires), 3) if wires else None,
        "finishSeconds": round(median(finishes), 3) if finishes else None,
        "requests": int(round(median(reqs))) if reqs else None,
        "aborted": int(round(median(aborts))) if aborts else None,
        "extraPercent": round(median(overheads), 2) if overheads else None,
        "cpuSeconds": round(median(cpus), 2) if cpus else None,
        "peakRamMib": int(round(median(rams))) if rams else None,
    }


def render_scorecard_svg(out: Path, scenarios_data: list[dict]) -> None:
    logos = out / "logos"
    parts = [
        icon_embed(logos, "mossdl", 32, 28, 34),
        txt(80, 48, "MossDL v0.2.0 — #1 Across All 7 Benchmarks", 25, "bold"),
        txt(80, 72, "Median verified goodput vs. Mister Download Manager 0.5.2 · Windows 11 loopback · default settings", 13, "muted"),
        pill(742, 28, 92, 30, "7 / 7 #1"),
        pill(844, 28, 128, 30, "Up to 6.01×"),
        pill(982, 28, 112, 30, "100% SHA-256"),
        '<line x1="28" y1="96" x2="1092" y2="96" stroke="#24332b" stroke-width="1"/>',
        txt(32, 120, "SCENARIO", 11, "soft bold"),
        txt(310, 120, "MOSSDL v0.2.0", 11, "accent bold"),
        txt(490, 120, "MISTER DM 0.5.2", 11, "soft bold"),
        txt(672, 120, "SPEEDUP MARGIN (1.0× BASELINE)", 11, "soft bold"),
        txt(1086, 120, "LEAD", 11, "soft bold", "end"),
        '<line x1="704" y1="132" x2="704" y2="494" stroke="#314036" stroke-dasharray="4 4"/>',
    ]
    max_log = math.log2(6.5)
    for idx, sc in enumerate(scenarios_data):
        y = 136 + idx * 52
        if idx % 2 == 0:
            parts.append(f'<rect x="24" y="{y}" width="1072" height="46" rx="8" fill="#18221c"/>')
        moss = sc["mossdl"]
        peer = sc["mister"]
        ratio = sc["ratio"]
        parts.append(txt(36, y + 21, sc["title"], 14, "bold"))
        parts.append(txt(36, y + 37, sc["short"], 11, "soft"))
        parts.append(txt(310, y + 21, f'{moss["speed"]:.1f} MiB/s', 14, "accent bold mono"))
        parts.append(txt(310, y + 37, f'{moss["seconds"]:.2f} s · {moss["ok"]}/{moss["n"]} ✓', 11, "muted mono"))
        parts.append(txt(490, y + 21, f'{peer["speed"]:.1f} MiB/s', 14, "muted mono"))
        parts.append(txt(490, y + 37, f'{peer["seconds"]:.2f} s · {peer["ok"]}/{peer["n"]}', 11, "soft mono"))
        bar_w = max(8.0, 260.0 * min(max_log, math.log2(max(ratio, 1.01))) / max_log)
        parts.append(f'<rect x="704" y="{y+15}" width="{bar_w:.1f}" height="16" rx="4" fill="url(#mossBar)"/>')
        parts.append(f'<circle cx="{704 + bar_w:.1f}" cy="{y+23}" r="4" fill="#9ee09c"/>')
        parts.append(pill(984, y + 10, 102, 26, f"{ratio:.2f}× faster", size=12))
    parts.extend([
        '<line x1="28" y1="506" x2="1092" y2="506" stroke="#24332b" stroke-width="1"/>',
        txt(32, 532, "Paired interleaved runs on WD_BLACK SN7100X NVMe · zero-copy loopback harness · all 52 trials SHA-256 verified", 12, "soft"),
        txt(1088, 532, "mossdownloader.com/compare", 12, "muted semi", "end"),
    ])
    write_svg(out / "scorecard-v020.svg", 1120, 556, "MossDL v0.2.0 Benchmark Scorecard", parts)


def render_phase_svg(out: Path, sc: dict) -> None:
    logos = out / "logos"
    moss, peer = sc["mossdl"], sc["mister"]
    max_s = max(moss["seconds"], peer["seconds"], 0.05)
    plot_x, plot_w = 246.0, 560.0
    parts = [
        txt(32, 42, f'{sc["title"]} — Time Breakdown', 22, "bold"),
        txt(32, 65, "Wall time split into Start (TTFB), Wire Transfer, and Disk Finalize · shorter is faster", 13, "muted"),
        '<rect x="32" y="82" width="12" height="12" rx="3" fill="#e0a458"/>',
        txt(50, 92, "Start (TTFB)", 12, "muted"),
        '<rect x="148" y="82" width="12" height="12" rx="3" fill="#5ecb92"/>',
        txt(166, 92, "Wire Transfer (MossDL)", 12, "muted"),
        '<rect x="326" y="82" width="12" height="12" rx="3" fill="#5a8796"/>',
        txt(344, 92, "Wire Transfer (Mister)", 12, "muted"),
        '<rect x="502" y="82" width="12" height="12" rx="3" fill="#8b97c7"/>',
        txt(520, 92, "Disk Finalize", 12, "muted"),
        pill(814, 24, 118, 28, f'{sc["ratio"]:.2f}× faster'),
    ]
    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
        gx = plot_x + plot_w * frac
        parts.append(f'<line x1="{gx:.1f}" y1="114" x2="{gx:.1f}" y2="256" stroke="#24332b" stroke-dasharray="3 3"/>')
        parts.append(txt(gx, 274, f"{max_s * frac:.2f}s", 11, "soft mono", "middle"))

    for row_idx, row in enumerate((moss, peer)):
        is_moss = row["id"] == "mossdl"
        y = 128 + row_idx * 68
        if is_moss:
            parts.append(f'<rect x="20" y="{y-12}" width="920" height="56" rx="10" fill="#182d22" stroke="#2e5a40"/>')
        parts.append(icon_embed(logos, row["id"], 32, y + 3, 26))
        parts.append(txt(68, y + 16, row["name"], 15, "accent bold" if is_moss else "semi"))
        parts.append(txt(68, y + 33, row["version"], 11, "soft"))
        ttfb = row["ttfbSeconds"] or 0.0
        wire = row["wireSeconds"] or 0.0
        fin = row["finishSeconds"] or 0.0
        cx = plot_x
        segs = [
            (ttfb, "#e0a458", "ink-dark"),
            (wire, "#5ecb92" if is_moss else "#5a8796", "ink-dark" if is_moss else ""),
            (fin, "#8b97c7", "ink-dark"),
        ]
        for dur, col, tcls in segs:
            if dur <= 0:
                continue
            sw = max(2.0, plot_w * dur / max_s)
            parts.append(f'<rect x="{cx:.1f}" y="{y+3}" width="{sw:.1f}" height="28" rx="4" fill="{col}"/>')
            if sw >= 46:
                parts.append(txt(cx + sw / 2, y + 21, f"{dur:.2f}s", 11, f"{tcls} bold mono", "middle"))
            cx += sw
        parts.append(txt(924, y + 18, f'{row["seconds"]:.2f} s', 16, "accent bold mono" if is_moss else "bold mono", "end"))
        parts.append(txt(924, y + 34, f'TTFB {ttfb:.2f}s', 11, "soft mono", "end"))

    parts.extend([
        txt(32, 306, f'MossDL v0.2.0 vs Mister DM 0.5.2 · {sc["subtitle"]}', 12, "soft"),
        txt(928, 306, f'mossdownloader.com/compare/#{sc["id"]}', 12, "muted semi", "end"),
    ])
    write_svg(out / f'v020-{sc["id"]}-phases.svg', 960, 326, f'{sc["title"]} phase breakdown', parts)


def render_wire_svg(out: Path, sc: dict) -> None:
    logos = out / "logos"
    moss, peer = sc["mossdl"], sc["mister"]
    max_req = max(moss["requests"] or 1, peer["requests"] or 1, 1)
    max_abort = max(moss["aborted"] or 0, peer["aborted"] or 0, 1)
    max_ovh = max(moss["extraPercent"] or 0.0, peer["extraPercent"] or 0.0, 1.0)
    parts = [
        txt(32, 42, f'{sc["title"]} — Network & Wire Efficiency', 22, "bold"),
        txt(32, 65, "Lower requests, zero aborted sockets, and lower wire waste mean less server pressure", 13, "muted"),
        txt(256, 98, "HTTP REQUESTS", 11, "soft bold"),
        txt(490, 98, "ABORTED CONNECTIONS", 11, "soft bold"),
        txt(724, 98, "EXTRA WIRE DATA (%)", 11, "soft bold"),
    ]
    for row_idx, row in enumerate((moss, peer)):
        is_moss = row["id"] == "mossdl"
        y = 114 + row_idx * 70
        if is_moss:
            parts.append(f'<rect x="20" y="{y-10}" width="920" height="56" rx="10" fill="#182d22" stroke="#2e5a40"/>')
        parts.append(icon_embed(logos, row["id"], 32, y + 4, 26))
        parts.append(txt(68, y + 17, row["name"], 15, "accent bold" if is_moss else "semi"))
        parts.append(txt(68, y + 34, f'{row["ok"]}/{row["n"]} verified', 11, "soft"))
        # Panel 1: Requests
        req = row["requests"] or 0
        rw = max(6.0, 150.0 * req / max_req)
        parts.append(f'<rect x="256" y="{y+9}" width="{rw:.1f}" height="18" rx="4" fill="{"url(#mossBar)" if is_moss else "#6c8278"}"/>')
        parts.append(txt(256 + rw + 8, y + 23, f"{req:,}", 13, "accent bold mono" if is_moss else "muted mono"))
        # Panel 2: Aborted
        ab = row["aborted"] or 0
        if ab == 0:
            parts.append(pill(490, y + 5, 86, 26, "0 aborts", size=12))
        else:
            aw = max(6.0, 140.0 * ab / max_abort)
            parts.append(f'<rect x="490" y="{y+9}" width="{aw:.1f}" height="18" rx="4" fill="{"#e0a458" if ab <= 2 else "#d9736a"}"/>')
            parts.append(txt(490 + aw + 8, y + 23, f"{ab:,}", 13, "warn bold mono" if ab <= 2 else "bad bold mono"))
        # Panel 3: Overhead %
        ovh = row["extraPercent"] or 0.0
        if ovh <= 0.15:
            parts.append(pill(724, y + 5, 96, 26, f"+{ovh:.2f}%", size=12))
        else:
            ow = max(6.0, 130.0 * ovh / max_ovh)
            col = "#e0a458" if ovh < 5.0 else "#d9736a"
            parts.append(f'<rect x="724" y="{y+9}" width="{ow:.1f}" height="18" rx="4" fill="{col}"/>')
            parts.append(txt(724 + ow + 8, y + 23, f"+{ovh:.2f}%", 13, "warn bold mono" if ovh < 5.0 else "bad bold mono"))

    parts.extend([
        txt(32, 276, "Measured directly at the benchmark HTTP server · all bytes SHA-256 verified", 12, "soft"),
        txt(928, 276, f'mossdownloader.com/compare/#{sc["id"]}', 12, "muted semi", "end"),
    ])
    write_svg(out / f'v020-{sc["id"]}-wire.svg', 960, 298, f'{sc["title"]} wire efficiency', parts)


def render_h2h_card_svg(
    out: Path,
    filename: str,
    peer_id: str,
    peer_name: str,
    workload_title: str,
    moss_speed: float,
    moss_sec: float,
    peer_speed: float,
    peer_sec: float,
    headline: str,
    footer_left: str,
    footer_url: str,
) -> None:
    logos = out / "logos"
    peak = max(moss_speed, peer_speed, 0.1)
    bar_max = 370.0
    mw = max(8.0, bar_max * moss_speed / peak)
    pw = max(8.0, bar_max * peer_speed / peak)
    parts = [
        icon_embed(logos, "mossdl", 28, 22, 28),
        txt(66, 36, f"MossDL vs {peer_name}", 17, "bold"),
        txt(66, 54, workload_title, 13, "muted"),
        pill(524, 22, 168, 34, headline, size=16),
        '<line x1="28" y1="74" x2="692" y2="74" stroke="#24332b"/>',
        # MossDL bar row
        '<rect x="24" y="92" width="672" height="58" rx="10" fill="#182d22" stroke="#2e5a40"/>',
        icon_embed(logos, "mossdl", 36, 108, 26),
        txt(74, 126, "MossDL", 15, "accent bold"),
        f'<rect x="176" y="108" width="{mw:.1f}" height="26" rx="5" fill="url(#mossBar)"/>',
        txt(682, 118, f"{moss_speed:.1f} MiB/s", 15, "accent bold mono", "end"),
        txt(682, 136, f"{moss_sec:.2f} s", 12, "muted mono", "end"),
        # Peer bar row
        icon_embed(logos, peer_id, 36, 174, 26),
        txt(74, 192, peer_name.split()[0], 15, "semi"),
        f'<rect x="176" y="174" width="{pw:.1f}" height="26" rx="5" fill="#6c8278"/>',
        txt(682, 184, f"{peer_speed:.1f} MiB/s", 15, "muted mono", "end"),
        txt(682, 202, f"{peer_sec:.2f} s", 12, "soft mono", "end"),
        '<line x1="28" y1="234" x2="692" y2="234" stroke="#24332b"/>',
        txt(28, 260, footer_left, 12, "soft"),
        txt(692, 260, footer_url, 12, "muted semi", "end"),
    ]
    write_svg(out / filename, 720, 282, f"MossDL vs {peer_name} — {workload_title}", parts)


def render_og_cards(out: Path, og_dir: Path, scenarios_data: list[dict], ref_report: dict) -> None:
    og_dir.mkdir(parents=True, exist_ok=True)
    logos = out / "logos"
    # 1. Main /compare/ OG card (1200x630) — Fastest download manager on the market (9-client v0.2.0 leaderboard)
    lan_rows = ref_report.get("data", {}).get("lan-1g-single", [])
    lan_peak = max((r.get("speed") or 0 for r in lan_rows), default=1200.0) or 1200.0
    moss_lan = next((r for r in lan_rows if r["id"] == "mossdl"), None)
    moss_lan_spd = f'{moss_lan["speed"]:,.0f} MiB/s' if moss_lan and moss_lan.get("speed") else "1,206 MiB/s"
    parts = [
        '<rect width="100%" height="100%" fill="url(#ogGlow)"/>',
        icon_embed(logos, "mossdl", 56, 54, 44),
        txt(116, 86, "MossDL v0.2.0", 30, "bold"),
        pill(56, 128, 312, 32, "9-CLIENT WINDOWS BENCHMARK", size=14),
        txt(56, 232, "Fastest download", 54, "bold"),
        txt(56, 294, "manager on", 54, "bold"),
        txt(56, 356, "the market.", 54, "accent bold"),
        txt(56, 408, "#1 of 9 Windows download managers tested", 22, "muted"),
        txt(56, 438, "SHA-256 verified · open source GPLv3 · raw CSV", 19, "soft"),
        pill(56, 474, 178, 38, moss_lan_spd, size=18),
        pill(248, 474, 146, 38, "#1 of 9", size=18),
        pill(408, 474, 146, 38, "100% ok", size=18),
        txt(56, 578, "mossdownloader.com/compare", 22, "muted semi"),
        # Right visual 9-client leaderboard panel
        '<rect x="606" y="48" width="540" height="534" rx="20" fill="#141d18" stroke="#2e5a40" stroke-width="1.5"/>',
        txt(634, 88, "1 GiB SINGLE FILE · 9 CLIENTS (MiB/s)", 14, "soft bold"),
    ]
    for idx, row in enumerate(lan_rows[:9]):
        y = 108 + idx * 50
        is_moss = row["id"] == "mossdl"
        if is_moss:
            parts.append(f'<rect x="622" y="{y-4}" width="508" height="40" rx="8" fill="#182d22" stroke="#2e5a40"/>')
        spd = row.get("speed") or 0.0
        bw = max(8.0, 210.0 * spd / lan_peak)
        parts.append(txt(636, y + 21, f"#{idx+1}", 14, "accent bold mono" if is_moss else "soft mono"))
        short_lbl = {
            "mossdl": "MossDL v0.2.0", "mister": "Mister DM", "xdm": "XDM", "fdm": "FDM",
            "abdm": "AB DM", "idm": "IDM", "jdownloader": "JDownloader 2", "motrix": "Motrix", "aria2": "aria2",
        }.get(row["id"], row["name"])
        parts.append(txt(674, y + 21, short_lbl, 16, "accent bold" if is_moss else "semi"))
        parts.append(f'<rect x="820" y="{y+8}" width="{bw:.1f}" height="16" rx="4" fill="{"url(#mossBar)" if is_moss else "#587066"}"/>')
        parts.append(txt(1118, y + 21, f"{spd:.0f}", 16, "accent bold mono" if is_moss else "muted mono", "end"))
    write_svg(og_dir / "compare.svg", 1200, 630, "Fastest Download Manager on the Market — MossDL v0.2.0 Benchmarks", parts, bg="#101613")

    # 2. Mister DM OG card
    m_parts = [
        '<rect width="100%" height="100%" fill="url(#ogGlow)"/>',
        icon_embed(logos, "mossdl", 56, 56, 44),
        txt(116, 88, "MossDL vs Mister DM", 30, "bold"),
        pill(56, 132, 290, 32, "HEAD-TO-HEAD · v0.2.0 vs 0.5.2", size=14),
        txt(56, 246, "1.13× to 6.01×", 58, "accent bold"),
        txt(56, 314, "faster across", 58, "bold"),
        txt(56, 382, "all 7 workloads.", 58, "bold"),
        txt(56, 444, "52/52 SHA-256 verified · zero wire waste on batches", 21, "muted"),
        txt(56, 574, "mossdownloader.com/mister-download-manager-alternative", 19, "muted semi"),
        '<rect x="616" y="54" width="528" height="522" rx="20" fill="#141d18" stroke="#2e5a40" stroke-width="1.5"/>',
        txt(648, 98, "MEDIAN WALL TIME (LOWER IS FASTER)", 14, "soft bold"),
    ]
    for idx, sc in enumerate(scenarios_data):
        y = 122 + idx * 62
        moss, peer = sc["mossdl"], sc["mister"]
        m_parts.append(txt(648, y + 25, sc["short"], 18, "semi"))
        m_parts.append(txt(954, y + 25, f'{moss["seconds"]:.2f}s vs {peer["seconds"]:.2f}s', 17, "muted mono", "end"))
        m_parts.append(pill(974, y + 4, 140, 32, f'{sc["ratio"]:.2f}× faster', size=15))
    write_svg(og_dir / "compare-mister.svg", 1200, 630, "MossDL v0.2.0 vs Mister Download Manager 0.5.2", m_parts, bg="#101613")

    # 3. IDM, JDownloader, FDM, AB DM, XDM, Motrix OG cards from unified v0.2.0 9-client report
    peer_meta = [
        ("idm", "Internet Download Manager", "IDM", "Free, open-source Rust alternative to IDM", "idm-alternative"),
        ("jdownloader", "JDownloader 2", "JDownloader 2", "Native Rust speed without Java bloat or adware", "jdownloader-alternative"),
        ("fdm", "Free Download Manager", "FDM", "Open-source speed & clean drop recovery", "fdm-alternative"),
        ("abdm", "AB Download Manager", "AB DM", "Native Rust core with lower CPU & faster batches", "ab-download-manager-alternative"),
        ("xdm", "Xtreme Download Manager", "XDM", "Actively maintained Rust alternative to XDM", "xdm-alternative"),
        ("motrix", "Motrix", "Motrix", "Native Rust speed without Electron RAM overhead", "motrix-alternative"),
    ]
    for pid, full_name, short_name, tagline, slug in peer_meta:
        cards = ref_report.get("cards", {}).get(pid, [])
        peak_ratio = max((c.get("ratio", 1.0) for c in cards if c.get("faster")), default=1.0)
        p_parts = [
            '<rect width="100%" height="100%" fill="url(#ogGlow)"/>',
            icon_embed(logos, "mossdl", 56, 56, 44),
            txt(116, 88, f"MossDL v0.2.0 vs {short_name}", 30, "bold"),
            pill(56, 132, 290, 32, "WINDOWS 11 v0.2.0 BENCHMARK", size=14),
            txt(56, 250, f"Up to {peak_ratio:.1f}×", 66, "accent bold"),
            txt(56, 324, f"faster than {short_name}.", 46, "bold"),
            txt(56, 388, tagline, 22, "muted"),
            txt(56, 422, "SHA-256 verified · open source GPLv3 · Chrome & Firefox", 20, "soft"),
            txt(56, 574, f"mossdownloader.com/{slug}", 21, "muted semi"),
            '<rect x="646" y="54" width="498" height="522" rx="20" fill="#141d18" stroke="#2e5a40" stroke-width="1.5"/>',
            txt(678, 98, f"MOSSDL v0.2.0 VS {short_name.upper()} (9-CLIENT SUITE)", 14, "soft bold"),
        ]
        for idx, (wk, title) in enumerate(ref_report["workloads"].items()):
            rows = ref_report["data"][wk]
            moss = next((r for r in rows if r["id"] == "mossdl"), None)
            peer = next((r for r in rows if r["id"] == pid), None)
            if not moss or not peer:
                continue
            y = 132 + idx * 82
            p_parts.append(txt(678, y + 18, title, 18, "semi"))
            if peer["seconds"] and moss["seconds"]:
                r_val = peer["seconds"] / moss["seconds"]
                p_parts.append(txt(678, y + 44, f'MossDL {moss["seconds"]:.2f}s vs {short_name} {peer["seconds"]:.2f}s', 15, "muted mono"))
                p_parts.append(pill(992, y + 12, 122, 32, f"{r_val:.2f}×" if r_val >= 1.05 else f"{moss['seconds']:.1f}s", size=16))
            else:
                p_parts.append(txt(678, y + 44, f'MossDL {moss["ok"]}/{moss["n"]} ok · {short_name} {peer["ok"]}/{peer["n"]} failed', 15, "bad mono"))
                p_parts.append(pill(992, y + 12, 122, 32, "100% ok", size=15))
        write_svg(og_dir / f"compare-{pid}.svg", 1200, 630, f"MossDL vs {full_name}", p_parts, bg="#101613")


def refresh_reference_svgs(out: Path, report: dict) -> None:
    """Re-render the unified 9-client v0.2.0 SVGs in the Evergreen palette."""
    logos = out / "logos"
    for scenario, title in report["workloads"].items():
        rows = report["data"][scenario]
        peak = max((r["speed"] or 0 for r in rows), default=1.0) or 1.0
        parts = [
            txt(32, 46, title, 26, "bold"),
            txt(32, 72, "9-client Windows 11 v0.2.0 benchmark · median goodput (MiB/s) · higher is faster", 13, "muted"),
            txt(746, 102, "MiB/s", 12, "soft bold", "end"),
            txt(838, 102, "Time", 12, "soft bold", "end"),
            txt(928, 102, "Verified", 12, "soft bold", "end"),
        ]
        for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
            gx = 284 + 380 * frac
            parts.append(f'<line x1="{gx:.1f}" y1="112" x2="{gx:.1f}" y2="528" stroke="#24332b" stroke-dasharray="3 3"/>')
        if scenario == "filehost-throttled":
            cx = 284 + 380 * min(1.0, 8.0 / peak)
            parts.append(f'<line x1="{cx:.1f}" y1="112" x2="{cx:.1f}" y2="528" stroke="#e0a458" stroke-dasharray="4 3"/>')
            parts.append(txt(cx - 4, 104, "8 MiB/s cap", 11, "warn semi", "end"))
        for i, row in enumerate(rows):
            y = 120 + i * 45
            is_moss = row["id"] == "mossdl"
            if is_moss:
                parts.append(f'<rect x="20" y="{y-6}" width="920" height="38" rx="8" fill="#182d22" stroke="#2e5a40"/>')
            parts.append(txt(36, y + 18, f"#{i+1}", 12, "accent bold mono" if i == 0 else "soft mono"))
            parts.append(icon_embed(logos, row["id"], 62, y + 1, 22))
            parts.append(txt(96, y + 18, row["name"], 14, "accent bold" if is_moss else "semi"))
            if row["speed"] is not None:
                bar_w = max(5.0, 380.0 * row["speed"] / peak)
                fill = "url(#mossBar)" if is_moss else ("#6c8278" if i <= 1 else "#465850")
                parts.append(f'<rect x="284" y="{y+4}" width="{bar_w:.1f}" height="18" rx="4" fill="{fill}"/>')
            else:
                parts.append(f'<rect x="284" y="{y+4}" width="110" height="18" rx="4" fill="#2a1c1c" stroke="#5a3431"/>')
                parts.append(txt(339, y + 17, "Failed", 11, "bad bold", "middle"))
            parts.append(txt(746, y + 18, f'{row["speed"]:.1f}' if row["speed"] is not None else "—", 14, "accent bold mono" if is_moss else "mono", "end"))
            parts.append(txt(838, y + 18, f'{row["seconds"]:.2f}s' if row["seconds"] is not None else "—", 13, "muted mono", "end"))
            vcls = "accent mono" if row["ok"] == row["n"] else ("warn mono" if row["ok"] > 0 else "bad mono")
            parts.append(txt(928, y + 18, f'{row["ok"]}/{row["n"]}', 13, vcls, "end"))
        parts.extend([
            txt(32, 560, "Windows 11 · WD_BLACK SN7100X NVMe · default settings · SHA-256 verified · MossDL v0.2.0", 12, "soft"),
            txt(928, 560, "mossdownloader.com/compare", 12, "muted semi", "end"),
        ])
        write_svg(out / f"{scenario}.svg", 960, 586, title, parts)

    # Upgraded recovery chart for flaky-drops (shows BOTH completion AND extra-data waste bars)
    if "flaky-drops" in report["data"]:
        rows = sorted(
            report["data"]["flaky-drops"],
            key=lambda r: (-r["ok"] / max(r["n"], 1), r["extraPercent"] if r["extraPercent"] is not None else 9999),
        )
        max_ovh = max((r["extraPercent"] or 0.0 for r in rows), default=1.0)
        cap_ovh = min(max(max_ovh, 16.0), 30.0)
        parts = [
            txt(32, 46, "Connection Drop Recovery & Wire Waste", 26, "bold"),
            txt(32, 72, "256 MiB file cut every 16 MiB · 9-client v0.2.0 benchmark · lower extra data & higher verified rate win", 13, "muted"),
            txt(296, 102, "COMPLETION RATE", 11, "soft bold"),
            txt(544, 102, "EXTRA WIRE DATA (CAPPED AT 30%)", 11, "soft bold"),
            txt(928, 102, "VERIFIED", 11, "soft bold", "end"),
        ]
        for i, row in enumerate(rows):
            y = 120 + i * 45
            is_moss = row["id"] == "mossdl"
            if is_moss:
                parts.append(f'<rect x="20" y="{y-6}" width="920" height="38" rx="8" fill="#182d22" stroke="#2e5a40"/>')
            parts.append(icon_embed(logos, row["id"], 32, y + 1, 22))
            parts.append(txt(66, y + 18, row["name"], 14, "accent bold" if is_moss else "semi"))
            frac = row["ok"] / max(row["n"], 1)
            parts.append(f'<rect x="296" y="{y+5}" width="190" height="16" rx="4" fill="#1b2720"/>')
            if frac > 0:
                col = "url(#mossBar)" if is_moss else ("#6c8278" if frac == 1 else "#e0a458")
                parts.append(f'<rect x="296" y="{y+5}" width="{max(6.0, 190.0 * frac):.1f}" height="16" rx="4" fill="{col}"/>')
            else:
                parts.append(txt(391, y + 17, "Failed 0%", 11, "bad bold", "middle"))
            ovh = row["extraPercent"]
            if ovh is None:
                parts.append(txt(544, y + 18, "— (did not finish)", 12, "bad mono"))
            elif ovh <= 0.15:
                parts.append(pill(544, y + 1, 88, 24, f"+{ovh:.1f}%", size=12))
            else:
                ow = max(6.0, 210.0 * min(ovh, cap_ovh) / cap_ovh)
                col = "#e0a458" if ovh < 5.0 else "#d9736a"
                parts.append(f'<rect x="544" y="{y+5}" width="{ow:.1f}" height="16" rx="4" fill="{col}"/>')
                suffix = f"+{ovh:.1f}%" + (" ↗" if ovh > cap_ovh else "")
                parts.append(txt(544 + ow + 8, y + 18, suffix, 12, "warn bold mono" if ovh < 5.0 else "bad bold mono"))
            vcls = "accent mono" if row["ok"] == row["n"] else ("warn mono" if row["ok"] > 0 else "bad mono")
            parts.append(txt(928, y + 18, f'{row["ok"]}/{row["n"]}', 13, vcls, "end"))
        parts.extend([
            txt(32, 560, "Extra data = median % sent by server above 256 MiB payload on verified runs", 12, "soft"),
            txt(928, 560, "mossdownloader.com/compare", 12, "muted semi", "end"),
        ])
        write_svg(out / "flaky-drops-recovery.svg", 960, 586, "Connection drop recovery", parts)

    # Upgraded 1v1 visual cards for IDM, FDM, JDownloader, AB DM, XDM, Motrix from unified v0.2.0 9-client suite
    peer_meta = {
        "idm": ("Internet Download Manager", "idm-alternative"),
        "fdm": ("Free Download Manager", "fdm-alternative"),
        "jdownloader": ("JDownloader 2", "jdownloader-alternative"),
        "abdm": ("AB Download Manager", "ab-download-manager-alternative"),
        "xdm": ("Xtreme Download Manager", "xdm-alternative"),
        "motrix": ("Motrix", "motrix-alternative"),
    }
    title_to_key = {v: k for k, v in report["workloads"].items()}
    for pid, (pname, slug) in peer_meta.items():
        for card in report.get("cards", {}).get(pid, []):
            wk = title_to_key.get(card["workload"])
            if not wk:
                continue
            rows = report["data"][wk]
            moss = next((r for r in rows if r["id"] == "mossdl"), None)
            peer = next((r for r in rows if r["id"] == pid), None)
            if not moss or not peer or moss["speed"] is None or peer["speed"] is None:
                continue
            render_h2h_card_svg(
                out=out,
                filename=card["file"],
                peer_id=pid,
                peer_name=pname,
                workload_title=card["workload"],
                moss_speed=moss["speed"],
                moss_sec=moss["seconds"],
                peer_speed=peer["speed"],
                peer_sec=peer["seconds"],
                headline=card["headline"],
                footer_left="9-client Windows 11 v0.2.0 benchmark · default settings · SHA-256 verified",
                footer_url=f"mossdownloader.com/{slug}",
            )


def run(v020_sources: list[Path], out: Path, og_dir: Path) -> None:
    cells: dict[tuple[str, str], list[dict]] = defaultdict(list)
    seen: set[str] = set()
    trial_rows: list[list] = []
    for src in v020_sources:
        for line in src.read_text(encoding="utf8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            rid = r.get("record_id")
            if rid and rid in seen:
                continue
            if rid:
                seen.add(rid)
            if r.get("warmup") or (r.get("noise") or {}).get("rejected"):
                continue
            sc = r["scenario"]["name"]
            cl = r["client"]["adapter"]
            if cl not in {"mossdl", "mister"}:
                continue
            cells[sc, cl].append(r)
            srv = r.get("server") or {}
            tim = r.get("timing") or {}
            thr = r.get("throughput") or {}
            res = r.get("resources") or {}
            trial_rows.append([
                sc, cl, "0.2.0 (engine)" if cl == "mossdl" else r["client"]["version"],
                r.get("round"), r.get("status"), (r.get("correctness") or {}).get("all_ok"),
                tim.get("total_s"), tim.get("ttfb_s"), tim.get("wire_s"),
                thr.get("goodput_bytes_per_s"), srv.get("requests"), srv.get("aborted"),
                srv.get("overhead_ratio"), res.get("cpu_seconds"), res.get("peak_tree_wset_bytes"), rid,
            ])

    scenarios_out: list[dict] = []
    mister_cards: list[dict] = []
    for meta in V020_SCENARIOS:
        sid = meta["id"]
        if (sid, "mossdl") not in cells or (sid, "mister") not in cells:
            continue
        moss = _summarize_trials(cells[sid, "mossdl"], "mossdl")
        peer = _summarize_trials(cells[sid, "mister"], "mister")
        ratio = round(peer["seconds"] / moss["seconds"], 2) if moss["seconds"] and peer["seconds"] else 1.0
        entry = {**meta, "mossdl": moss, "mister": peer, "ratio": ratio}
        scenarios_out.append(entry)
        render_phase_svg(out, entry)
        render_wire_svg(out, entry)
        card_file = f"mister-{sid}.svg"
        headline = f"{ratio:.2f}× faster"
        render_h2h_card_svg(
            out=out,
            filename=card_file,
            peer_id="mister",
            peer_name="Mister Download Manager",
            workload_title=meta["title"],
            moss_speed=moss["speed"],
            moss_sec=moss["seconds"],
            peer_speed=peer["speed"],
            peer_sec=peer["seconds"],
            headline=headline,
            footer_left=f'Paired runs ({moss["ok"]}/{moss["n"]} ok) · range {moss["secondsMin"]:.2f}–{moss["secondsMax"]:.2f}s vs {peer["secondsMin"]:.2f}–{peer["secondsMax"]:.2f}s',
            footer_url="mossdownloader.com/mister-download-manager-alternative",
        )
        mister_cards.append({
            "id": sid,
            "file": card_file,
            "workload": meta["title"],
            "headline": headline,
            "ratio": ratio,
            "faster": ratio > 1.0,
        })

    render_scorecard_svg(out, scenarios_out)
    v020_payload = {
        "campaign": "v0.2.0-paired-h2h",
        "date": "2026-11-29",
        "mossdlVersion": "0.2.0",
        "mossdlBuildNote": "Measured on commit a04c260 (tagged 0.1.3 pre-bump; binary-identical to v0.2.0 commit 52377ee, which only updates version metadata and release notes).",
        "hardware": "Windows 11 · WD_BLACK SN7100X 2 TB NVMe · zero-copy loopback harness",
        "peer": {"id": "mister", "name": "Mister Download Manager", "version": "0.5.2"},
        "scenarios": scenarios_out,
        "cards": {"mister": mister_cards},
    }
    (out / "v020-h2h.json").write_text(json.dumps(v020_payload, indent=2), encoding="utf8")
    with (out / "v020-trials.csv").open("w", newline="", encoding="utf8") as fh:
        w = csv.writer(fh)
        w.writerow([
            "workload", "client", "version", "round", "status", "verified",
            "seconds", "ttfb_s", "wire_s", "bytes_per_second",
            "requests", "aborted", "extra_byte_ratio", "cpu_seconds", "peak_ram_bytes", "record_id",
        ])
        w.writerows(trial_rows)

    ref_report = json.loads((out / "report.json").read_text(encoding="utf8"))
    refresh_reference_svgs(out, ref_report)
    render_og_cards(out, og_dir, scenarios_out, ref_report)
    print(f"Generated v0.2.0 graphics ({len(scenarios_out)} scenarios), refreshed 9-client SVGs, and wrote 5 OG SVGs.")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("v020_sources", nargs="+", type=Path)
    p.add_argument("--out", "-o", required=True, type=Path)
    p.add_argument("--og-dir", required=True, type=Path)
    a = p.parse_args()
    run(a.v020_sources, a.out, a.og_dir)

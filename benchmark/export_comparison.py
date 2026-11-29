"""Build shareable SVGs and privacy-filtered trial data from one or more campaign JSONLs."""
import argparse
import base64
import csv
import json
from collections import Counter, defaultdict
from html import escape
from pathlib import Path
from random import Random
from statistics import median

WORKLOADS = {
    "lan-1g-single": "One 1 GiB file",
    "many-100x10m": "100 files of 10 MiB",
    "filehost-throttled": "Rate-limited host",
    "high-latency": "Delayed responses",
    "flaky-drops": "Interrupted connections",
}
CLIENTS = set("mossdl aria2 abdm fdm idm jdownloader mister motrix xdm".split())
STYLE = (
    "<style>"
    "text{font-family:'Segoe UI',system-ui,-apple-system,Arial,sans-serif;fill:#eaf4eb}"
    ".muted{fill:#9fb3a5}.accent{fill:#a9dc95}.bold{font-weight:700}.semi{font-weight:600}"
    "</style>"
)


def label(x, y, value, size, kind="", anchor="start"):
    return f'<text x="{x}" y="{y}" font-size="{size}" class="{kind}" text-anchor="{anchor}">{escape(str(value))}</text>'


def svg(path: Path, width: int, height: int, title: str, parts: list[str]) -> None:
    path.write_text(
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img"><title>{escape(title)}</title>{STYLE}'
        f'<rect width="100%" height="100%" rx="16" fill="#131e18" stroke="#24382c" stroke-width="1"/>'
        + "".join(parts)
        + "</svg>",
        encoding="utf8",
    )


def _client_icon(out: Path, client_id: str, x: int, y: int) -> str:
    icon = out / "logos" / f"{client_id}.png"
    if icon.exists():
        encoded = base64.b64encode(icon.read_bytes()).decode()
        return f'<image href="data:image/png;base64,{encoded}" x="{x}" y="{y}" width="26" height="26"/>'
    # Crisp monochrome CLI badge fallback (e.g. aria2)
    return (
        f'<rect x="{x}" y="{y}" width="26" height="26" rx="6" fill="#22332a" stroke="#365043"/>'
        f'<text x="{x+13}" y="{y+17}" font-size="11" class="muted bold" text-anchor="middle">&gt;_</text>'
    )


def chart(out: Path, scenario: str, rows: list[dict]) -> None:
    parts = [
        label(32, 48, WORKLOADS[scenario], 30, "bold"),
        label(32, 76, "Median goodput · MiB/s · higher is faster", 16, "muted"),
        label(740, 76, "MiB/s", 14, "muted", "end"),
        label(848, 76, "Verified", 14, "muted", "end"),
    ]
    peak = max((r["speed"] or 0 for r in rows), default=0) or 1
    for i, row in enumerate(rows):
        y = 104 + i * 44
        is_moss = row["id"] == "mossdl"
        if is_moss:
            parts.append(f'<rect x="20" y="{y-7}" width="840" height="40" rx="8" fill="#1c3024" stroke="#2f543e"/>')
        parts.append(_client_icon(out, row["id"], 32, y))
        parts.append(label(68, y + 19, row["name"], 16, "accent bold" if is_moss else "semi"))
        if row["speed"] is not None:
            colour = "#a9dc95" if is_moss else "#7d8e86"
            width = max(4.0, 355 * row["speed"] / peak)
            parts.append(f'<rect x="300" y="{y+4}" width="{width:.2f}" height="18" rx="4" fill="{colour}"/>')
        value = f'{row["speed"]:.1f}' if row["speed"] is not None else "—"
        parts.append(label(740, y + 19, value, 16, "accent bold" if is_moss else "", "end"))
        parts.append(label(848, y + 19, f'{row["ok"]}/{row["n"]}', 15, "muted", "end"))
    parts.extend([
        label(32, 542, "Windows 11 · loopback · default transfer settings · SHA-256 verified", 15, "muted"),
        label(32, 568, "MossDL 0.1.2 engine · MossDL highlighted in green · right column shows verified/measured rounds", 14, "muted"),
    ])
    svg(out / f"{scenario}.svg", 880, 596, WORKLOADS[scenario], parts)


def recovery_chart(out: Path, rows: list[dict]) -> None:
    parts = [
        label(32, 48, "When a connection drops", 30, "bold"),
        label(32, 76, "256 MiB file · server cuts every connection after 16 MiB · lower extra data is better", 15, "muted"),
        label(730, 76, "Extra data", 14, "muted", "end"),
        label(848, 76, "Completed", 14, "muted", "end"),
    ]
    ordered = sorted(rows, key=lambda r: (-r["ok"] / max(r["n"], 1), r["extraPercent"] if r["extraPercent"] is not None else 9999))
    for i, row in enumerate(ordered):
        y = 104 + i * 44
        is_moss = row["id"] == "mossdl"
        if is_moss:
            parts.append(f'<rect x="20" y="{y-7}" width="840" height="40" rx="8" fill="#1c3024" stroke="#2f543e"/>')
        parts.append(_client_icon(out, row["id"], 32, y))
        parts.append(label(68, y + 19, row["name"], 16, "accent bold" if is_moss else "semi"))
        frac = row["ok"] / max(row["n"], 1)
        bar_w = max(4.0, 340 * frac) if frac > 0 else 0
        colour = "#a9dc95" if is_moss else ("#7d8e86" if frac == 1 else "#b87a6e")
        parts.append(f'<rect x="300" y="{y+4}" width="340" height="18" rx="4" fill="#1b2922"/>')
        if bar_w > 0:
            parts.append(f'<rect x="300" y="{y+4}" width="{bar_w:.2f}" height="18" rx="4" fill="{colour}"/>')
        extra = f'+{row["extraPercent"]:.1f}%' if row["extraPercent"] is not None else "—"
        parts.append(label(730, y + 19, extra, 16, "accent bold" if is_moss else "", "end"))
        parts.append(label(848, y + 19, f'{row["ok"]}/{row["n"]}', 15, "muted", "end"))
    parts.extend([
        label(32, 542, "Windows 11 · loopback · default transfer settings · SHA-256 verified", 15, "muted"),
        label(32, 568, "Extra data = median % sent by server above 256 MiB payload on verified runs", 14, "muted"),
    ])
    svg(out / "flaky-drops-recovery.svg", 880, 596, "When a connection drops", parts)


def export(
    sources: list[Path],
    out: Path,
    completed_only: bool = False,
    min_rounds: int = 3,
    overrides: list[Path] | None = None,
) -> None:
    out.mkdir(parents=True, exist_ok=True)
    cells: dict[tuple[str, str], list[dict]] = defaultdict(list)
    seen_ids: set[str] = set()

    def load_into(paths: list[Path], target: dict[tuple[str, str], list[dict]]) -> None:
        for source in paths:
            for line in source.read_text(encoding="utf8").splitlines():
                if not line.strip():
                    continue
                r = json.loads(line)
                rid = r.get("record_id")
                if rid and rid in seen_ids:
                    continue
                if rid:
                    seen_ids.add(rid)
                scenario, client = r["scenario"]["name"], r["client"]["adapter"]
                if scenario not in WORKLOADS or client not in CLIENTS or r["client"]["policy"] != "defaults":
                    continue
                noise = r.get("noise") or {}
                if r.get("warmup") or noise.get("rejected"):
                    continue
                target[scenario, client].append(r)

    load_into(sources, cells)
    for over in (overrides or []):
        over_cells: dict[tuple[str, str], list[dict]] = defaultdict(list)
        load_into([over], over_cells)
        for key, rs in over_cells.items():
            cells[key] = rs

    trial_rows = []
    for (scenario, client), rs in sorted(cells.items()):
        for round_num, r in enumerate(rs, 1):
            noise = r.get("noise") or {}
            trial_rows.append([
                scenario, client, r["client"]["version"], round_num, r["status"],
                r["correctness"]["all_ok"], (r.get("timing") or {}).get("total_s"),
                (r.get("throughput") or {}).get("goodput_bytes_per_s"),
                noise.get("outside_cpu_pct_machine"), bool(noise.get("retries_exhausted")),
                (r.get("server") or {}).get("overhead_ratio"), r.get("record_id"),
            ])

    complete = {
        s: title for s, title in WORKLOADS.items()
        if all(len(cells[s, c]) >= min_rounds for c in CLIENTS)
    }
    if not complete or (not completed_only and complete != WORKLOADS):
        missing = {s: {c: len(cells[s, c]) for c in sorted(CLIENTS) if len(cells[s, c]) < min_rounds}
                   for s in WORKLOADS if s not in complete}
        raise ValueError(f"Complete workloads: {list(complete)}; incomplete: {missing}")

    data = {}
    cards = {}
    for scenario in complete:
        summaries = []
        for client in sorted(CLIENTS):
            trials = cells[scenario, client]
            good = [r for r in trials if r["status"] == "ok" and r["correctness"]["all_ok"]]
            info = trials[0]["client"]
            overhead = [
                r["server"]["overhead_ratio"] for r in good
                if (r.get("server") or {}).get("overhead_ratio") is not None
            ]
            summaries.append(dict(
                id=client, name=info["name"], version=info["version"],
                ok=len(good), n=len(trials),
                extraPercent=100 * median(overhead) if overhead else None,
                statuses=dict(Counter(r["status"] for r in trials)),
                seconds=median(r["timing"]["total_s"] for r in good) if good else None,
                speed=median(r["throughput"]["goodput_bytes_per_s"] / 1048576 for r in good) if good else None,
            ))
        data[scenario] = sorted(summaries, key=lambda r: -(r["speed"] or 0))
        chart(out, scenario, data[scenario])
        if scenario == "flaky-drops":
            recovery_chart(out, data[scenario])

        for peer in ("idm", "fdm", "jdownloader"):
            a_trials = [r for r in cells[scenario, "mossdl"] if r["status"] == "ok" and r["correctness"]["all_ok"]]
            b_trials = [r for r in cells[scenario, peer] if r["status"] == "ok" and r["correctness"]["all_ok"]]
            k = min(len(a_trials), len(b_trials))
            if k < min_rounds:
                continue
            pairs = list(zip(a_trials[:k], b_trials[:k]))

            def ratio(sample):
                return median(b["timing"]["total_s"] for _, b in sample) / median(a["timing"]["total_s"] for a, _ in sample)

            rng = Random(27)
            ratios = sorted(ratio(rng.choices(pairs, k=k)) for _ in range(5000))
            a_med = median(pair[0]["timing"]["total_s"] for pair in pairs)
            b_med = median(pair[1]["timing"]["total_s"] for pair in pairs)
            name = pairs[0][1]["client"]["name"]
            r_val = ratio(pairs)
            headline = f"{r_val:.2f}× as fast" if ratios[124] > 1 else f"{a_med:.2f} s vs {b_med:.2f} s"
            file = f"{peer}-{scenario}.svg"
            svg(out / file, 640, 280, f"MossDL vs {name}", [
                label(30, 41, f"MossDL vs {name}", 22, "semi"),
                label(30, 112, headline, 54, "accent bold"),
                label(30, 156, WORKLOADS[scenario], 24, "semi"),
                label(30, 197, f"MossDL {a_med:.2f} s  /  {name} {b_med:.2f} s", 19),
                label(30, 234, f"Windows loopback · default settings · {k} paired rounds", 16, "muted"),
                label(30, 259, f"Ratio of medians · bootstrap 95% interval {ratios[124]:.2f}–{ratios[4874]:.2f}", 14, "muted"),
            ])
            cards.setdefault(peer, []).append(dict(
                file=file, workload=WORKLOADS[scenario], headline=headline,
                ratio=round(r_val, 2), faster=ratios[124] > 1,
            ))

    with (out / "trials.csv").open("w", newline="", encoding="utf8") as stream:
        writer = csv.writer(stream)
        writer.writerow(
            "workload client version round status verified seconds bytes_per_second "
            "outside_cpu_pct noise_retries_exhausted extra_byte_ratio record_id".split()
        )
        writer.writerows(row for row in trial_rows if row[0] in complete)
    (out / "report.json").write_text(
        json.dumps(dict(workloads=complete, data=data, cards=cards), indent=2),
        encoding="utf8",
    )
    print(f"Exported {len(complete)} workloads to {out}: {list(complete)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("sources", nargs="+", type=Path, help="One or more campaign JSONL files")
    parser.add_argument("--override", action="append", default=[], type=Path, help="JSONL files replacing matching (scenario, client) cells")
    parser.add_argument("--out", "-o", required=True, type=Path, help="Output directory (e.g. website/public/benchmarks)")
    parser.add_argument("--completed-only", action="store_true", help="Export only fully measured workloads")
    parser.add_argument("--min-rounds", type=int, default=3, help="Minimum measured rounds per client")
    args = parser.parse_args()
    export(args.sources, args.out, args.completed_only, args.min_rounds, args.override)

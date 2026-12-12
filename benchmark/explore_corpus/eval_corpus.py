"""CLI runner for evaluating Explore v2 across corpus splits (offline or live)."""
from __future__ import annotations

import argparse
import json
import time
import urllib.parse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterable

from benchmark.explore_corpus.loader import DEFAULT_CORPUS_PATH, CorpusEntry, load_corpus, validate_corpus
from benchmark.explore_corpus.plugin_gap import DEFAULT_PLUGINS_INDEX, PluginGapAnalyzer, PluginIndexMatcher
from benchmark.explore_corpus.recorder import DEFAULT_SNAPSHOTS_DIR, SnapshotRecorder, extract_elements_and_candidates

DEFAULT_LIVE_CONVOLUTED_PATH = Path(__file__).resolve().parent / "live_convoluted.json"

_RESOLVED_OUTCOMES: frozenset[str] = frozenset({
    "resolved_file",
    "resolved_collection",
    "known_hoster_landing",
    "provider_handoff",
    "direct_file",
    "multipart_package",
})
_GATED_OUTCOMES: frozenset[str] = frozenset({
    "captcha_or_waf_gate",
    "monetized_shortlink_gate",
    "captcha_gate",
    "login_gate",
})


def _host_of(url: str) -> str:
    return (urllib.parse.urlsplit(url or "").hostname or "").lower().removeprefix("www.")


def evaluate_offline_entry(
    entry: CorpusEntry,
    recorder: SnapshotRecorder,
    matcher: PluginIndexMatcher,
) -> dict[str, Any]:
    """Evaluate a single CorpusEntry strictly from its local offline snapshot."""
    began = time.monotonic()
    base: dict[str, Any] = {
        "site_id": entry.id,
        "domain": entry.domain,
        "url": entry.url,
        "split": entry.split,
        "tier": entry.tier,
        "archetype": entry.archetype,
        "expected_outcome": entry.expected_outcome,
        "expected_terminal_host": entry.expected_terminal_host,
        "discovery_ok": False,
        "outcome": "missing_snapshot",
        "terminal_host": "",
        "terminal_url": "",
        "plugin_matched": None,
        "plugin_id": None,
        "resolution_succeeded": False,
        "first_candidate": "",
        "first_score": 0,
        "ms": 0,
    }
    if not recorder.exists(entry.id):
        base["ms"] = round((time.monotonic() - began) * 1000)
        return base

    snap = recorder.load(entry.id)
    candidates = snap.candidates
    if not candidates and snap.html.strip():
        _, candidates = extract_elements_and_candidates(snap.html, snap.final_url or snap.url)

    actionable = [
        c for c in candidates
        if not c.get("is_chrome") and c.get("followable", True)
        and str(c.get("target_url") or "").startswith(("http://", "https://"))
    ]
    actionable.sort(
        key=lambda c: (
            1 if c.get("is_best") else 0,
            1 if c.get("category") == "high_utility" else 0,
            int(c.get("score") or 0),
        ),
        reverse=True,
    )

    if actionable:
        top = actionable[0]
        target_url = str(top.get("target_url") or "")
        target_host = _host_of(target_url)
        matched, plugin_id = matcher.match(target_url or target_host)
        base["discovery_ok"] = True
        base["first_candidate"] = str(top.get("text") or "").strip()[:80]
        base["first_score"] = int(top.get("score") or 0)
        base["terminal_url"] = target_url
        base["terminal_host"] = target_host
        base["plugin_matched"] = matched
        base["plugin_id"] = plugin_id
        if matched:
            base["outcome"] = "provider_handoff"
            base["resolution_succeeded"] = True
        elif top.get("is_multipart"):
            base["outcome"] = "multipart_package"
            base["resolution_succeeded"] = True
        elif top.get("category") == "high_utility" or int(top.get("score") or 0) >= 60:
            base["outcome"] = "resolved_file"
            base["resolution_succeeded"] = True
        else:
            base["outcome"] = "low_confidence_candidate"
            base["resolution_succeeded"] = False
    else:
        base["outcome"] = "failed_no_candidate"

    base["ms"] = round((time.monotonic() - began) * 1000)
    return base


def evaluate_live_entry(entry: CorpusEntry, matcher: PluginIndexMatcher) -> dict[str, Any]:
    """Evaluate a single CorpusEntry against live network via explore_eval.evaluate_site."""
    from benchmark.harness.explore_eval import evaluate_site

    raw = evaluate_site({
        "name": entry.id,
        "url": entry.url,
        "split": entry.split,
        "category": entry.archetype,
    })
    terminal_url = str(raw.get("first_url") or "")
    terminal_host = str(raw.get("terminal_host") or "").lower().removeprefix("www.")
    if not terminal_host and raw.get("hosts_visited"):
        terminal_host = str(raw["hosts_visited"][-1]).lower().removeprefix("www.")
    matched, plugin_id = matcher.match(terminal_url or terminal_host) if terminal_host else (None, None)
    outcome = str(raw.get("outcome") or "unknown")
    return {
        "site_id": entry.id,
        "domain": entry.domain,
        "url": entry.url,
        "split": entry.split,
        "tier": entry.tier,
        "archetype": entry.archetype,
        "expected_outcome": entry.expected_outcome,
        "expected_terminal_host": entry.expected_terminal_host,
        "discovery_ok": bool(raw.get("discovery_ok")),
        "outcome": outcome,
        "terminal_host": terminal_host,
        "terminal_url": terminal_url,
        "plugin_matched": matched,
        "plugin_id": plugin_id,
        "resolution_succeeded": outcome in _RESOLVED_OUTCOMES,
        "first_candidate": str(raw.get("first_candidate") or ""),
        "first_score": int(raw.get("first_score") or 0),
        "error": str(raw.get("error") or ""),
        "ms": int(raw.get("ms") or 0),
    }


def _bucket_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    total = len(rows)
    if total == 0:
        return {"total": 0, "evaluated": 0, "missing_snapshots": 0, "discovery_rate": 0.0, "resolution_rate": 0.0, "gated": 0}
    missing = sum(1 for r in rows if r.get("outcome") == "missing_snapshot")
    evaluated = total - missing
    disc = sum(1 for r in rows if r.get("discovery_ok"))
    resolved = sum(1 for r in rows if r.get("resolution_succeeded"))
    gated = sum(1 for r in rows if r.get("outcome") in _GATED_OUTCOMES)
    denom = max(1, evaluated)
    return {
        "total": total,
        "evaluated": evaluated,
        "missing_snapshots": missing,
        "discovery_ok": disc,
        "resolved": resolved,
        "gated": gated,
        "discovery_rate": round(disc / denom, 4),
        "resolution_rate": round(resolved / denom, 4),
    }


def summarize_metrics(
    results: Iterable[dict[str, Any]],
    *,
    plugins_index: Path | str = DEFAULT_PLUGINS_INDEX,
) -> dict[str, Any]:
    rows = list(results)
    by_tier: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_archetype: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        by_tier[str(r.get("tier") or "unknown")].append(r)
        by_archetype[str(r.get("archetype") or "unknown")].append(r)

    gap_analyzer = PluginGapAnalyzer(index_path=plugins_index)
    gap_report = gap_analyzer.analyze(rows)

    return {
        "overall": _bucket_metrics(rows),
        "by_tier": {k: _bucket_metrics(v) for k, v in sorted(by_tier.items())},
        "by_archetype": {k: _bucket_metrics(v) for k, v in sorted(by_archetype.items())},
        "plugin_gap": gap_report,
    }


def run_evaluation(
    *,
    split: str = "val",
    mode: str = "offline",
    limit: int | None = None,
    corpus_path: Path | str = DEFAULT_CORPUS_PATH,
    snapshots_dir: Path | str = DEFAULT_SNAPSHOTS_DIR,
    plugins_index: Path | str = DEFAULT_PLUGINS_INDEX,
    workers: int = 4,
    convoluted_live: bool = False,
) -> dict[str, Any]:
    if convoluted_live:
        corpus_path = DEFAULT_LIVE_CONVOLUTED_PATH
        validate_corpus(corpus_path, min_domains=30, check_ratios=False, raise_on_error=True)
        entries = load_corpus(corpus_path, split=split, limit=limit, validate=False)
    else:
        entries = load_corpus(corpus_path, split=split, limit=limit, validate=True)
    matcher = PluginIndexMatcher(index_path=plugins_index)
    if mode == "offline":
        recorder = SnapshotRecorder(snapshots_dir)
        results = [evaluate_offline_entry(e, recorder, matcher) for e in entries]
    elif mode == "live":
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            results = list(pool.map(lambda e: evaluate_live_entry(e, matcher), entries))
    else:
        raise ValueError(f"Unsupported mode '{mode}'; expected 'offline' or 'live'")

    summary = summarize_metrics(results, plugins_index=plugins_index)
    return {
        "split": split,
        "mode": mode,
        "limit": limit,
        "summary": summary,
        "results": results,
    }


def _print_summary(report: dict[str, Any]) -> None:
    s = report["summary"]
    ov = s["overall"]
    print(f"\n=== Explore v2 Corpus Eval (split={report['split']}, mode={report['mode']}) ===")
    print(
        f"  Overall: {ov['evaluated']}/{ov['total']} evaluated "
        f"(missing_snapshots={ov['missing_snapshots']}) | "
        f"disc={100*ov['discovery_rate']:.1f}% | resolved={100*ov['resolution_rate']:.1f}%"
    )
    print("\n  By Tier:")
    for tier, m in s["by_tier"].items():
        print(
            f"    {tier:12s}: eval={m['evaluated']:3d}/{m['total']:3d} | "
            f"disc={100*m['discovery_rate']:5.1f}% | resolved={100*m['resolution_rate']:5.1f}%"
        )
    print("\n  By Archetype:")
    for arch, m in s["by_archetype"].items():
        print(
            f"    {arch:30s}: eval={m['evaluated']:3d}/{m['total']:3d} | "
            f"disc={100*m['discovery_rate']:5.1f}% | resolved={100*m['resolution_rate']:5.1f}%"
        )
    gs = s["plugin_gap"]["summary"]
    print(
        f"\n  Plugin Gap: terminal_hits={gs['with_terminal_host']} | "
        f"supported={gs['supported_hits']} (broken={gs['broken_supported_hits']}) | "
        f"unsupported={gs['unsupported_hits']} ({gs['unique_missing_hosts']} unique hosts)"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=["train", "val", "frozen_holdout", "all"], default="val")
    parser.add_argument("--mode", choices=["offline", "live"], default="offline")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS_PATH)
    parser.add_argument(
        "--convoluted-live",
        action="store_true",
        help="Evaluate against live_convoluted.json (real multi-hop convoluted URLs).",
    )
    parser.add_argument("--snapshots", type=Path, default=DEFAULT_SNAPSHOTS_DIR)
    parser.add_argument("--plugins-index", type=Path, default=DEFAULT_PLUGINS_INDEX)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--out-json", type=Path, default=None)
    parser.add_argument("--out-md", type=Path, default=None)
    args = parser.parse_args(argv)

    report = run_evaluation(
        split=args.split,
        mode=args.mode,
        limit=args.limit,
        corpus_path=args.corpus,
        snapshots_dir=args.snapshots,
        plugins_index=args.plugins_index,
        workers=args.workers,
        convoluted_live=args.convoluted_live,
    )
    _print_summary(report)

    if args.out_json:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    if args.out_md:
        args.out_md.parent.mkdir(parents=True, exist_ok=True)
        args.out_md.write_text(PluginGapAnalyzer.to_markdown(report["summary"]["plugin_gap"]), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

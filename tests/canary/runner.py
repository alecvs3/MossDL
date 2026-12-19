"""Parallel Layer 3 live canary runner and Plugin Health Scorecard generator."""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import urllib.parse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine import http_client, route_http  # noqa: E402
from engine.plugin_catalog import load_manifest  # noqa: E402
from engine.plugins import _matches_manifest  # noqa: E402
from tests.canary.classifier import BOT_CHALLENGE, DEAD_FIXTURE, HANDOFF_CATEGORIES, NEEDS_AUTH, PARSER_BROKEN, TRANSPORT_REJECTED  # noqa: E402
from tests.canary.ladder import LadderResult, run_plugin_ladder  # noqa: E402

MANIFEST_PATH = Path(__file__).resolve().parent / "manifest.json"
INDEX_PATH = REPO_ROOT / "plugins" / "plugins_index.json"
DEFAULT_SCORECARD = Path(__file__).resolve().parent / "scorecard.json"
DEFAULT_TRACES = Path(__file__).resolve().parent / "traces"

_HOST_LOCKS_GUARD = threading.Lock()
_HOST_SEMAPHORES: dict[str, threading.Semaphore] = {}


def _host_semaphore(url: str, fallback: str) -> threading.Semaphore:
    host = (urllib.parse.urlsplit(url).hostname or fallback).lower()
    with _HOST_LOCKS_GUARD:
        sem = _HOST_SEMAPHORES.get(host)
        if sem is None:
            sem = threading.Semaphore(1)
            _HOST_SEMAPHORES[host] = sem
        return sem


def load_canary_manifest(manifest_path: Path = MANIFEST_PATH, index_path: Path = INDEX_PATH) -> tuple[dict[str, Any], list[str]]:
    """Load canary manifest and verify 100% coverage of plugins/plugins_index.json (>= 86)."""
    idx = json.loads(index_path.read_text(encoding="utf-8"))
    index_ids = [str(p["dir"]) for p in idx.get("plugins", [])]
    if len(index_ids) < 86:
        raise RuntimeError(f"plugins_index.json has {len(index_ids)} plugins, expected >= 86")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    entries = manifest.get("plugins") or []
    entry_ids = [str(e["plugin_id"]) for e in entries]
    if len(entry_ids) != len(set(entry_ids)):
        dups = [pid for pid, cnt in Counter(entry_ids).items() if cnt > 1]
        raise RuntimeError(f"Duplicate plugin_id(s) in canary manifest: {dups}")

    missing = sorted(set(index_ids) - set(entry_ids))
    extra = sorted(set(entry_ids) - set(index_ids))
    if missing or extra:
        raise RuntimeError(f"Canary manifest coverage mismatch: missing={missing}, extra={extra}")
    return manifest, index_ids


def _run_one_guarded(
    entry: dict[str, Any],
    *,
    traces_dir: Path,
    timeout: float,
    force_live: bool,
) -> LadderResult:
    sem = _host_semaphore(str(entry.get("url") or ""), str(entry["plugin_id"]))
    with sem:
        return run_plugin_ladder(entry, traces_dir=traces_dir, timeout=timeout, force_live=force_live)


def _offline_validate(entries: list[dict[str, Any]]) -> list[LadderResult]:
    results: list[LadderResult] = []
    for entry in entries:
        pid = str(entry["plugin_id"])
        url = str(entry.get("url") or "")
        live_status = str(entry.get("live_status") or "active")
        m = load_manifest(REPO_ROOT / "plugins" / pid)
        matched = bool(url and _matches_manifest(m, url))
        status = live_status if live_status in {NEEDS_AUTH, DEAD_FIXTURE} else ("PASS" if matched else "FAIL")
        results.append(LadderResult(
            plugin_id=pid,
            bucket=str(entry.get("bucket") or "discovery_fallback"),
            operation=str(entry.get("operation") or "resolve"),
            input_url=url,
            status=status,
            stage_reached="MATCH",
            classification=None if status == "PASS" else (live_status if status != "FAIL" else PARSER_BROKEN),
            reason="offline manifest+match ok" if matched else f"anchor URL failed _matches_manifest: {url!r}",
            supports_ranges=entry.get("supports_ranges"),
        ))
    return results


def _print_scorecard(results: list[LadderResult], total_index: int, elapsed_s: float) -> None:
    print(f"\n=== MossDL Sentinel Layer 3 Scorecard ({len(results)}/{total_index} plugins, {elapsed_s:.2f}s) ===")
    header = f"{'PLUGIN':20s} {'BUCKET':18s} {'STATUS':12s} {'STAGE':12s} {'CLASS':18s} {'MS':>7s}  {'DETAIL'}"
    print(header)
    print("-" * len(header))
    for r in sorted(results, key=lambda x: x.plugin_id):
        cls_label = r.classification or "-"
        diff_note = ""
        if r.cassette_diff.get("has_cassette") and not r.cassette_diff.get("matched"):
            diff_note = f" [cassette-diff: {r.cassette_diff.get('summary')}]"
        detail = (r.reason + diff_note)[:78]
        print(f"{r.plugin_id:20s} {r.bucket:18s} {r.status:12s} {r.stage_reached:12s} {cls_label:18s} {r.elapsed_ms:7.0f}  {detail}")

    status_counts = Counter(r.status for r in results)
    cls_counts = Counter(r.classification for r in results if r.classification)
    bucket_counts = Counter(r.bucket for r in results)
    print("\n--- Summary ---")
    print(f"Coverage: {len(results)}/{total_index} (100.0%)" if len(results) == total_index else f"Coverage: {len(results)}/{total_index}")
    print(f"Statuses: {dict(sorted(status_counts.items()))}")
    print(f"Classes : {dict(sorted(cls_counts.items()))}")
    print(f"Buckets : {dict(sorted(bucket_counts.items()))}")

    handoff = [r for r in results if r.classification in HANDOFF_CATEGORIES]
    if handoff:
        print("\n--- httptoolkit-mcp MITM Handoff Recommended ---")
        print(f"{len(handoff)} plugin(s) hit BOT_CHALLENGE / TRANSPORT_REJECTED: {', '.join(r.plugin_id for r in handoff[:20])}")
        print("1. Call MCP `httptoolkit-mcp::activate_interceptor` -> `intercept_fresh_terminal` (or `intercept_chrome`).")
        print("2. Re-run `python tests/canary/runner.py --plugin <id>` inside the intercepted shell to capture live TLS/header/cookie flow.")
        print("3. Inspect `tests/canary/traces/<id>.har.json` and update `engine/providers/` or `tests/canary/vcr/recorder.py`.")


def build_scorecard_payload(results: list[LadderResult], total_index: int, elapsed_s: float) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "index_total": total_index,
        "evaluated": len(results),
        "coverage_pct": round((len(results) / max(1, total_index)) * 100.0, 2),
        "elapsed_seconds": round(elapsed_s, 2),
        "summary": {
            "pass": sum(r.status == "PASS" for r in results),
            "needs_auth": sum(r.status == NEEDS_AUTH for r in results),
            "dead_fixture": sum(r.status == DEAD_FIXTURE for r in results),
            "fail": sum(r.status == "FAIL" for r in results),
            "by_classification": dict(sorted(Counter(r.classification for r in results if r.classification).items())),
            "by_bucket": dict(sorted(Counter(r.bucket for r in results).items())),
        },
        "plugins": [r.to_dict() for r in sorted(results, key=lambda x: x.plugin_id)],
    }


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Run MossDL Sentinel Layer 3 parallel live canary scorecard")
    parser.add_argument("--concurrency", type=int, default=10, help="Worker thread count (8..12 recommended, default 10)")
    parser.add_argument("--bucket", choices=("permanent_public", "keep_alive", "discovery_fallback"), help="Filter to one anchor bucket")
    parser.add_argument("--plugin", action="append", help="Filter to specific plugin ID(s), comma-separated or repeated")
    parser.add_argument("--json-out", type=Path, default=DEFAULT_SCORECARD, help="Output JSON scorecard path")
    parser.add_argument("--traces-dir", type=Path, default=DEFAULT_TRACES, help="Directory for scrubbed .har.json traces")
    parser.add_argument("--timeout", type=float, default=30.0, help="Per-HTTP-request timeout in seconds")
    parser.add_argument("--force-live", action="store_true", help="Attempt live calls even for NEEDS_AUTH / DEAD_FIXTURE entries")
    parser.add_argument("--offline-validate", action="store_true", help="Validate full index coverage and MATCH stage offline")
    parser.add_argument("--strict", action="store_true", help="Exit non-zero if any live-runnable plugin fails")
    args = parser.parse_args(argv)

    manifest, index_ids = load_canary_manifest()
    entries = list(manifest["plugins"])
    if args.bucket:
        entries = [e for e in entries if e.get("bucket") == args.bucket]
    if args.plugin:
        wanted = {p.strip() for raw in args.plugin for p in raw.split(",") if p.strip()}
        entries = [e for e in entries if e["plugin_id"] in wanted]
    if not entries:
        print("No matching plugins selected.", file=sys.stderr)
        return 1

    t0 = time.perf_counter()
    http_client.clearance_cache.clear()
    route_http.set_active_route("direct", None)
    route_http.bind_task_route(None)

    try:
        if args.offline_validate:
            results = _offline_validate(entries)
        else:
            workers = max(1, min(int(args.concurrency), len(entries)))
            results = []
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {
                    pool.submit(
                        _run_one_guarded, e,
                        traces_dir=args.traces_dir, timeout=args.timeout, force_live=args.force_live,
                    ): e["plugin_id"]
                    for e in entries
                }
                for fut in as_completed(futures):
                    results.append(fut.result())
    finally:
        http_client.close_sessions()

    elapsed_s = time.perf_counter() - t0
    _print_scorecard(results, len(index_ids), elapsed_s)
    payload = build_scorecard_payload(results, len(index_ids), elapsed_s)
    args.json_out.parent.mkdir(parents=True, exist_ok=True)
    args.json_out.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"\nScorecard written to {args.json_out}")

    if args.offline_validate and any(r.status == "FAIL" for r in results):
        return 1
    if args.strict and any(r.status == "FAIL" for r in results):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Super-fast two-tier Explore auditor.

Tier A (default, <0.5s, zero network):
    Audits DomCleaner, ElementScorer, followable qualification, bot-protection
    fingerprinting, and orchestrator tier routing against an in-memory corpus.

Tier B (--live or --url <URL>, ~2-6s, on-demand only):
    Audits live sites concurrently via ThreadPoolExecutor with tight per-URL
    budgets and warm Clearcote/Patchright session reuse, writing a structured
    JSON report to .test-artifacts/explore-audit.json.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import sys
import time
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.dom_cleaner import DomCleaner
from engine.element_scorer import ElementScorer
from engine.explore_orchestrator import detect_bot_protection, orchestrate_explore
from engine.media_extractor import MediaExtractor

OFFLINE_CORPUS: list[dict[str, Any]] = [
    {
        "name": "cloudflare_challenge",
        "url": "https://cf.example/dl",
        "status": 403,
        "headers": {"cf-mitigated": "challenge"},
        "html": "<html><title>Just a moment...</title><body><div class='cf-turnstile'></div></body></html>",
        "expect_bot": True,
        "expect_min_elements": 0,
    },
    {
        "name": "reddit_block_shell",
        "url": "https://www.reddit.com/r/test/comments/abc/demo/",
        "status": 403,
        "headers": {},
        "html": "<html><body>Whoa there, pardner! You've been blocked by network security.</body></html>",
        "expect_bot": True,
        "expect_min_elements": 0,
    },
    {
        "name": "empty_spa_shell",
        "url": "https://spa.example/app",
        "status": 200,
        "headers": {},
        "html": '<html><body><div id="root"></div><script src="/bundle.js"></script></body></html>',
        "expect_bot": True,
        "expect_min_elements": 0,
    },
    {
        "name": "direct_archive_page",
        "url": "https://mirror.example/release",
        "status": 200,
        "headers": {},
        "html": '<html><title>Release</title><body><a href="https://cdn.example/app-v1.0.zip">Download app-v1.0.zip (120 MB)</a></body></html>',
        "expect_bot": False,
        "expect_min_elements": 1,
    },
    {
        "name": "malformed_schemes_terminal",
        "url": "https://dead.example/end",
        "status": 200,
        "headers": {},
        "html": '<html><body><a href="JAVASCRIPT:void(0)">JS</a><a href="mailto:test@example.com">Mail</a><a href="tel:1234">Call</a></body></html>',
        "expect_bot": False,
        "expect_min_elements": 1,
        "expect_all_unfollowable": True,
    },
    {
        "name": "countdown_hoster",
        "url": "https://hoster.example/f/123",
        "status": 200,
        "headers": {},
        "html": '<html><body><p>Please wait 5 seconds</p><form method="POST" action="/dl"><input type="hidden" name="tk" value="abc"/><button>Download</button></form></body></html>',
        "expect_bot": True,
        "expect_min_elements": 1,
    },
]

DEFAULT_LIVE_URLS = [
    "https://example.com/",
    "https://www.youtube.com/watch?v=jNQXAC9IVRw",
    "https://www.reddit.com/r/pics/",
]


def run_offline_audit() -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for case in OFFLINE_CORPUS:
        t0 = time.perf_counter()
        cleaner = DomCleaner(base_url=case["url"])
        cleaner.feed(case["html"])
        bot_signals = detect_bot_protection(case["status"], case["headers"], case["html"], cleaner)
        scored = ElementScorer.score_all(cleaner.elements, source_url=case["url"])
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)

        ok = True
        reasons: list[str] = []
        if bool(bot_signals) != case["expect_bot"]:
            ok = False
            reasons.append(f"bot_signals={bot_signals} (expected {case['expect_bot']})")
        if len(scored) < case["expect_min_elements"]:
            ok = False
            reasons.append(f"elements={len(scored)} < {case['expect_min_elements']}")
        if case.get("expect_all_unfollowable") and any(e.followable for e in scored):
            ok = False
            reasons.append("expected all elements unfollowable")

        results.append({
            "name": case["name"],
            "tier": "offline",
            "latency_ms": elapsed_ms,
            "bot_signals": bot_signals,
            "elements": len(scored),
            "followable": sum(1 for e in scored if e.followable),
            "status": "PASS" if ok else "FAIL",
            "detail": "; ".join(reasons),
        })
    return results


def _audit_live_url(url: str, *, force_headless: bool, use_browser: bool) -> dict[str, Any]:
    from engine.browser_solver import solver_daemon

    t0 = time.perf_counter()
    media = MediaExtractor(timeout=10.0)
    try:
        res = orchestrate_explore(
            url,
            force_headless=force_headless,
            media_extractor=media,
            solver_daemon=solver_daemon if use_browser else None,
        )
        elems = res.get("elements") or []
        return {
            "name": url,
            "tier": res.get("tier_used", "unknown"),
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            "bot_signals": res.get("bot_signals") or [],
            "elements": len(elems),
            "downloadable": sum(1 for e in elems if e.get("file_kind", "other") != "other"),
            "followable": sum(1 for e in elems if e.get("followable")),
            "terminal": bool(res.get("terminal")),
            "status": "PASS" if (len(elems) > 0 or res.get("terminal")) else "WARN",
            "detail": res.get("terminal_reason") or "",
        }
    except Exception as exc:
        return {
            "name": url,
            "tier": "error",
            "latency_ms": round((time.perf_counter() - t0) * 1000, 1),
            "bot_signals": [],
            "elements": 0,
            "downloadable": 0,
            "followable": 0,
            "terminal": False,
            "status": "FAIL",
            "detail": str(exc),
        }


def run_live_audit(urls: list[str], *, force_headless: bool, use_browser: bool, workers: int) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(urls)))) as pool:
        futs = {pool.submit(_audit_live_url, u, force_headless=force_headless, use_browser=use_browser): u for u in urls}
        for fut in as_completed(futs):
            results.append(fut.result())
    return results


def print_table(rows: list[dict[str, Any]], total_ms: float) -> None:
    print(f"{'STATUS':<6} {'TIER':<20} {'MS':>7} {'ELEM':>5} {'FLW':>4}  TARGET / DETAIL")
    print("-" * 88)
    for r in rows:
        extra = f"  [{r['detail']}]" if r.get("detail") else ""
        bots = f" bots={','.join(r['bot_signals'])}" if r.get("bot_signals") else ""
        print(
            f"{r['status']:<6} {str(r['tier'])[:20]:<20} {r['latency_ms']:>7.1f} "
            f"{r['elements']:>5} {r['followable']:>4}  {r['name']}{bots}{extra}"
        )
    print("-" * 88)
    passed = sum(1 for r in rows if r["status"] == "PASS")
    print(f"Summary: {passed}/{len(rows)} PASS in {total_ms:.1f}ms")


def main() -> int:
    parser = argparse.ArgumentParser(description="Fast two-tier MossDL Explore auditor")
    parser.add_argument("--live", action="store_true", help="Run parallel live-site audit")
    parser.add_argument("--url", action="append", default=[], help="Audit specific live URL(s)")
    parser.add_argument("--headless", action="store_true", help="Force Clearcote/Patchright headless mode")
    parser.add_argument("--no-browser", action="store_true", help="Disable Clearcote escalation during live audit")
    parser.add_argument("--workers", type=int, default=4, help="Parallel worker count for live audit")
    args = parser.parse_args()

    t0 = time.perf_counter()
    if args.live or args.url:
        urls = args.url if args.url else DEFAULT_LIVE_URLS
        rows = run_live_audit(urls, force_headless=args.headless, use_browser=not args.no_browser, workers=args.workers)
    else:
        rows = run_offline_audit()
    total_ms = (time.perf_counter() - t0) * 1000
    print_table(rows, total_ms)

    out_dir = ROOT / ".test-artifacts"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "explore-audit.json").write_text(json.dumps({"total_ms": round(total_ms, 1), "results": rows}, indent=2), encoding="utf-8")
    return 0 if all(r["status"] != "FAIL" for r in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main())

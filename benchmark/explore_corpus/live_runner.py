"""Autonomous live Explore evaluation, snapshot recording, and 4-bucket failure triager.

Runs MossDL's REAL engine (`PluginManager` + `orchestrate_explore` with
Static HTTP -> Clearcote/Patchright -> Camoufox + `HopSession` +
`RecursiveShortlinkResolver`) across `live_convoluted.json` splits, records
minimized attempt observations for offline diagnostics, and auto-classifies
every site into:
  - pass_direct / pass_plugin / pass_multipart (routes, not completed downloads)
  - bucket_a_ranking     (a plausible alternative exists, pending review)
  - bucket_b_plugin_gap  (reached terminal file host with missing/failing plugin)
  - bucket_c_mechanics   (live HTTP-200 non-gated page yielded 0 useful candidates or follow stalled)
  - bucket_d_gate        (honest CAPTCHA / WAF / login gate detected)
  - dead_upstream        (HTTP 404/410/DNS/timeout)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from benchmark.explore_corpus.eval_corpus import DEFAULT_LIVE_CONVOLUTED_PATH
from benchmark.explore_corpus.loader import CorpusEntry, load_corpus
from benchmark.explore_corpus.plugin_gap import PluginGapAnalyzer, PluginIndexMatcher
from benchmark.explore_corpus.attempt_ledger import AttemptLedger, DEFAULT_LEDGER_PATH
from engine.button_follower import is_file_response
from engine.explore_intent import creator_shop
from engine.explore_orchestrator import orchestrate_explore
from engine.explore_session import HopSession, is_locker_navigation, match_dedicated_plugin, source_referer
from engine.page_state_detector import is_monetized_gate_host
from engine.reliability import has_html_prefix
from engine.shortlinks import _is_resource_candidate
from engine.shortlink_resolver import RecursiveShortlinkResolver, is_navigation_noise

DEFAULT_REPORT_DIR = Path(__file__).resolve().parent / "reports"


@dataclass
class LiveSiteOutcome:
    id: str
    split: str
    domain: str
    url: str
    archetype: str
    expected_outcome: str
    expected_terminal_host: str | None
    status: str  # pass_plugin | pass_direct | pass_multipart | bucket_a_ranking | bucket_b_plugin_gap | bucket_c_mechanics | bucket_d_gate | dead_upstream
    tier_used: str = ""
    gated: bool = False
    gate_type: str = ""
    total_elements: int = 0
    top1_url: str = ""
    top1_score: int = 0
    top1_host: str = ""
    resolved_url: str = ""
    terminal_host: str = ""
    matched_plugin: str | None = None
    plugin_succeeded: bool = False
    best_valid_rank: int | None = None
    best_valid_url: str = ""
    elapsed_ms: int = 0
    detail: str = ""
    snapshot_saved: bool = False
    hop_trace: list[str] = field(default_factory=list)
    gate_host: str = ""
    gate_evidence: str = ""
    attempt_id: str | None = None


def _host_of(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")


def _host_matches(host: str, expected: str | None) -> bool:
    if not host or not expected:
        return False
    e = expected.lower().removeprefix("www.")
    return host == e or host.endswith("." + e)


def _probe_direct_binary(url: str, session: HopSession) -> bool:
    if _is_resource_candidate(url, url) or urllib.parse.urlsplit(url).path.lower().endswith(".svg"):
        return False
    from engine import http_client
    headers = session.headers_for(url)
    headers["Range"] = "bytes=0-511"
    try:
        resp = http_client.request("GET", url, headers=headers, timeout=12.0, stream=True)
        try:
            if 200 <= resp.status < 300:
                hdrs = {k.lower(): str(v) for k, v in (resp.headers or {}).items()}
                ctype = hdrs.get("content-type", "").lower()
                if any(k in ctype for k in ("javascript", "ecmascript", "text/css")):
                    return False
                if is_file_response(hdrs) is not None and not has_html_prefix(resp.read(512)):
                    return True
        finally:
            resp.close()
    except Exception:
        return False
    return False


def _is_valid_target_element(
    el: dict[str, Any],
    entry: CorpusEntry,
    plugin_matcher: PluginIndexMatcher,
) -> bool:
    url = str(el.get("target_url") or "")
    if not url.startswith(("http://", "https://")):
        return False
    if is_locker_navigation(url) or el.get("is_chrome") or el.get("payload_role") == "page_media" or el.get("file_kind") in {"pictures", "checksums"}:
        return False
    host = _host_of(url)
    if host != _host_of(entry.url) and _host_matches(host, entry.expected_terminal_host):
        return True
    if plugin_matcher.match(host)[0]:
        return True
    if el.get("is_shortlink"):
        return True
    if el.get("method", "GET").upper() == "POST":
        return True
    if str(el.get("file_kind") or "") in ("archives", "applications", "disk_images", "audio", "video"):
        return True
    return False


def _evaluate_one_site(
    entry: CorpusEntry, *, recorder: AttemptLedger | None, **kwargs: Any,
) -> LiveSiteOutcome:
    """Persist every eligible attempt, including failures before extraction."""
    if recorder is None or entry.split == "frozen_holdout":
        return _evaluate_site(entry, **kwargs)
    attempt_id = recorder.start(entry)
    observed: list[dict[str, Any]] = []
    try:
        result = _evaluate_site(entry, observed=observed, **kwargs)
    except BaseException as exc:
        recorder.fail(attempt_id, "runner_error" if isinstance(exc, Exception) else "interrupted")
        raise
    result.attempt_id = attempt_id
    if result.status == "runner_error":
        recorder.fail(attempt_id, "runner_error")
    else:
        try:
            recorder.finish(attempt_id, result, observed)
        except Exception:
            recorder.fail(attempt_id, "capture_error")
            raise
        result.snapshot_saved = True
    return result


def _evaluate_site(
    entry: CorpusEntry,
    *,
    plugins: Any,
    plugin_matcher: PluginIndexMatcher,
    observed: list[dict[str, Any]] | None = None,
    browser_solver: Any = None,
    use_browser: bool = True,
) -> LiveSiteOutcome:
    t0 = time.monotonic()
    session = HopSession()
    try:
        res = orchestrate_explore(
            entry.url,
            plugins=plugins,
            solver_daemon=browser_solver if use_browser else None,
            force_headless=False,
        )
    except Exception as exc:
        return LiveSiteOutcome(
            id=entry.id, split=entry.split, domain=entry.domain, url=entry.url,
            archetype=entry.archetype, expected_outcome=entry.expected_outcome,
            expected_terminal_host=entry.expected_terminal_host,
            status="runner_error", elapsed_ms=int((time.monotonic() - t0) * 1000),
            detail=f"orchestrate_error: {str(exc)[:140]}",
        )

    elapsed = int((time.monotonic() - t0) * 1000)
    tier_used = str(res.get("tier_used") or "")
    gated = bool(res.get("gated"))
    gate_type = str(res.get("gate_type") or "")
    elements: list[dict[str, Any]] = list(res.get("elements") or [])
    non_chrome = [e for e in elements if not e.get("is_chrome")]

    if observed is not None:
        observed.extend(elements)

    gate_host = ""
    gate_evidence = ""
    if gated:
        return LiveSiteOutcome(
            gate_host=res.get("gate_host") or _host_of(res.get("url") or entry.url), gate_evidence="page_detector",
            id=entry.id, split=entry.split, domain=entry.domain, url=entry.url,
            archetype=entry.archetype, expected_outcome=entry.expected_outcome,
            expected_terminal_host=entry.expected_terminal_host,
            status="bucket_d_gate", tier_used=tier_used, gated=True, gate_type=gate_type,
            total_elements=len(elements), elapsed_ms=elapsed,
            detail=str(res.get("terminal_reason") or gate_type)[:160],
        )

    if tier_used.startswith("plugin:") and elements:
        prov = tier_used.split(":", 1)[1]
        return LiveSiteOutcome(
            id=entry.id, split=entry.split, domain=entry.domain, url=entry.url,
            archetype=entry.archetype, expected_outcome=entry.expected_outcome,
            expected_terminal_host=entry.expected_terminal_host,
            status="pass_plugin", tier_used=tier_used, total_elements=len(elements),
            top1_url=str(elements[0].get("target_url") or ""),
            top1_score=int(elements[0].get("score") or 0),
            top1_host=str(elements[0].get("host") or ""),
            resolved_url=str(elements[0].get("target_url") or ""),
            terminal_host=_host_of(str(elements[0].get("target_url") or entry.url)),
            matched_plugin=prov, plugin_succeeded=True, best_valid_rank=1,
            best_valid_url=str(elements[0].get("target_url") or ""),
            elapsed_ms=elapsed, detail="tier0_plugin_direct",
        )

    if not non_chrome:
        term_reason = str(res.get("terminal_reason") or res.get("error") or "")
        is_dead = any(k in term_reason.lower() for k in ("404", "410", "timed out", "getaddrinfo", "connection", "ssl", "dns"))
        return LiveSiteOutcome(
            id=entry.id, split=entry.split, domain=entry.domain, url=entry.url,
            archetype=entry.archetype, expected_outcome=entry.expected_outcome,
            expected_terminal_host=entry.expected_terminal_host,
            status="dead_upstream" if is_dead else "bucket_c_mechanics",
            tier_used=tier_used, total_elements=len(elements), elapsed_ms=elapsed,
            detail=term_reason[:160] or "zero_non_chrome_elements",
        )

    # Identify top-1 and rank of first valid target in DOM.
    top1 = non_chrome[0]
    top1_url = str(top1.get("target_url") or "")
    top1_score = int(top1.get("score") or 0)
    top1_host = _host_of(top1_url)

    best_valid_rank: int | None = None
    best_valid_url = ""
    for idx, el in enumerate(non_chrome, start=1):
        if _is_valid_target_element(el, entry, plugin_matcher):
            best_valid_rank = idx
            best_valid_url = str(el.get("target_url") or "")
            break

    # Multi-hop resolution: Shortlink/POST -> optional Hop 2 Explore -> optional Clearcote button_follower.
    preview = top1.get("payload_role") == "page_media" or top1.get("file_kind") == "pictures"
    # A preview is evidence to try controls on the original page, never a
    # reason to crawl a CDN image as if it were a download intermediary.
    if creator_shop(top1_url):
        return LiveSiteOutcome(
            id=entry.id, split=entry.split, domain=entry.domain, url=entry.url,
            archetype=entry.archetype, expected_outcome=entry.expected_outcome,
            expected_terminal_host=entry.expected_terminal_host, status="bucket_c_mechanics",
            tier_used=tier_used, total_elements=len(elements), top1_url=top1_url,
            top1_score=top1_score, top1_host=top1_host, terminal_host=top1_host,
            elapsed_ms=elapsed, detail="creator_shop_requires_selection",
        )
    button = (top1.get("tag") == "button" and top1.get("followable")
              and top1.get("method", "GET").upper() == "GET" and not top1.get("is_shortlink"))
    session.referer = source_referer(entry.url, top1_url)
    resolved_url = entry.url if preview or button else top1_url
    matched_plugin = match_dedicated_plugin(plugins, top1_url) if top1_url and not preview else None
    plugin_succeeded = False
    follow_captcha = False
    verified_binary = False
    hop_trace: list[str] = ["preview:retry_source"] if preview else []

    def _try_shortlink(target_u: str, method: str = "GET", form_data: dict[str, Any] | None = None) -> str:
        nonlocal matched_plugin, follow_captcha, gate_host, gate_evidence
        try:
            resolver = RecursiveShortlinkResolver(max_hops=6, request_timeout=10.0, plugins=plugins, session=session)
            final_u, hops = asyncio.run(resolver.resolve_chain(target_u, method=method, form_data=form_data))
            for h in hops or []:
                if getattr(h, "captcha_encountered", False):
                    follow_captcha = True
                    gate_host = _host_of(final_u or target_u)
                    gate_evidence = "shortlink_detector"
                if getattr(h, "plugin_provider", None):
                    matched_plugin = str(h.plugin_provider)
            return final_u or target_u
        except Exception as exc:
            hop_trace.append(f"shortlink_err:{type(exc).__name__}")
            return target_u

    if not (preview or button) and not matched_plugin and top1_url.startswith(("http://", "https://")):
        method = str(top1.get("method") or "GET").upper()
        form_data = top1.get("form_data") if isinstance(top1.get("form_data"), dict) else None
        resolved_url = _try_shortlink(top1_url, method=method, form_data=form_data)
        if resolved_url != top1_url:
            hop_trace.append(f"shortlink->{_host_of(resolved_url)}")

    if is_monetized_gate_host(resolved_url) and not matched_plugin:
        gate_type = "monetized_ad_gate"
        follow_captcha = True

    # Hop 2: if still not a plugin or direct binary, re-explore the intermediary HTML page
    # (handles 2-stage hubs like sims4updates -> dinha-gamer.blogspot.com -> simfileshare,
    # gtaall/get-installer, gamemodding/getmod, 9minecraft/download-server).
    if not (preview or button) and not matched_plugin and not follow_captcha and resolved_url.startswith(("http://", "https://")):
        if _probe_direct_binary(resolved_url, session):
            verified_binary = True
        elif resolved_url != entry.url:
            try:
                res2 = orchestrate_explore(
                    resolved_url,
                    source_url=entry.url,
                    plugins=plugins,
                    solver_daemon=browser_solver if use_browser else None,
                    force_headless=False,
                )
                t2 = str(res2.get("tier_used") or "")
                if res2.get("gated"):
                    follow_captcha = True
                    gate_type = str(res2.get("gate_type") or "verification_gate")
                    gate_host = res2.get("gate_host") or _host_of(res2.get("url") or resolved_url)
                    gate_evidence = "page_detector"
                    hop_trace.append(f"hop2_gate:{gate_type}")
                elif t2.startswith("plugin:") and res2.get("elements"):
                    plugin_succeeded = True
                    matched_plugin = t2.split(":", 1)[1]
                    hop_trace.append(f"hop2_plugin:{matched_plugin}")
                else:
                    nc2 = [e for e in (res2.get("elements") or [])
                           if not e.get("is_chrome") and e.get("payload_role") != "page_media"
                           and int(e.get("score") or 0) > 15
                           and e.get("target_url") not in (entry.url, resolved_url)
                           and not is_navigation_noise(str(e.get("target_url") or ""))]
                    if not nc2:
                        hop_trace.append("hop2:no_eligible_link")
                    if nc2:
                        next_u = str(nc2[0].get("target_url") or "")
                        if next_u.startswith(("http://", "https://")) and next_u != resolved_url:
                            hop_trace.append(f"hop2->{_host_of(next_u)}")
                            session.referer = source_referer(resolved_url, next_u)
                            resolved_url = _try_shortlink(
                                next_u,
                                method=str(nc2[0].get("method") or "GET").upper(),
                                form_data=nc2[0].get("form_data") if isinstance(nc2[0].get("form_data"), dict) else None,
                            )
                            if not matched_plugin:
                                matched_plugin = match_dedicated_plugin(plugins, resolved_url)
                            if not matched_plugin and _probe_direct_binary(resolved_url, session):
                                verified_binary = True
            except Exception as exc:
                hop_trace.append(f"hop2_err:{type(exc).__name__}")

    if is_monetized_gate_host(resolved_url) and not (matched_plugin or verified_binary):
        gate_type = "monetized_ad_gate"
        follow_captcha = True

    # Hop 3: if still unresolved and Clearcote button_follower is available, let the browser click through!
    if (
        use_browser
        and browser_solver is not None
        and not matched_plugin
        and not verified_binary
        and not follow_captcha
        and resolved_url.startswith(("http://", "https://"))
    ):
        try:
            hint = None
            if button:
                hint = {"text": top1.get("text"), "element_id": top1.get("element_id"),
                        "tag": "button", "classes": top1.get("element_classes") or []}
                hop_trace.append("button:source_hint")
            bf = browser_solver.follow_download_sync(resolved_url, timeout_seconds=45.0, button_hint=hint)
            if isinstance(bf, dict) and bf.get("error"):
                hop_trace.append("bf_err:" + str(bf["error"])[:90])
            if isinstance(bf, dict):
                if bf.get("captcha"):
                    follow_captcha = True
                    hop_trace.append("bf:captcha")
                    gate_host = _host_of((bf.get("resume_state") or {}).get("url") or bf.get("final_url") or resolved_url)
                    gate_evidence = bf.get("captcha_evidence") or "browser_unspecified"
                elif is_monetized_gate_host(str(bf.get("final_url") or "")) and not bf.get("direct_url"):
                    follow_captcha = True
                    resolved_url = str(bf["final_url"])
                    gate_type = "monetized_ad_gate"
                elif bf.get("direct_url"):
                    resolved_url = str(bf["direct_url"])
                    verified_binary = not _is_resource_candidate(resolved_url, entry.url)
                    hop_trace.append("bf:direct_file" if verified_binary else "bf:rejected_resource")
                elif bf.get("plugin_provider"):
                    matched_plugin = str(bf["plugin_provider"])
                    resolved_url = str(bf.get("final_url") or resolved_url)
                    hop_trace.append(f"bf:plugin:{matched_plugin}")
                elif bf.get("final_url") and bf["final_url"] != resolved_url:
                    resolved_url = str(bf["final_url"])
                    hop_trace.append(f"bf->{_host_of(resolved_url)}")
                    if resolved_url.startswith(("https://", "http://")):
                        verified_binary = _probe_direct_binary(resolved_url, session)
        except Exception as exc:
            hop_trace.append(f"bf_err:{type(exc).__name__}")

    terminal_host = _host_of(resolved_url or top1_url)
    if not matched_plugin and resolved_url and resolved_url != entry.url and not verified_binary and not is_locker_navigation(resolved_url):
        matched_plugin = match_dedicated_plugin(plugins, resolved_url) or plugin_matcher.match(terminal_host)[1]

    # Check if top-1 resolved to a direct binary or a supported plugin host.
    if follow_captcha:
        gated = True
        gate_type = gate_type or "captcha_gate"
        status = "bucket_d_gate"
        detail = gate_type
    elif matched_plugin:
        status = "pass_plugin"
        detail = f"reached_plugin:{matched_plugin}"
    elif verified_binary:
        status = "pass_direct"
        detail = "browser_file_candidate" if "bf:direct_file" in hop_trace else "verified_direct_binary"
    elif top1.get("is_multipart") and str(top1.get("file_kind") or "") in ("archives", "applications"):
        status = "pass_multipart"
        detail = "multipart_archive_detected"
    elif not _host_matches(terminal_host, _host_of(entry.url)) and _host_matches(terminal_host, entry.expected_terminal_host):
        # Reached expected terminal file locker, but no plugin supports it -> Bucket B!
        status = "bucket_b_plugin_gap"
        detail = f"reached_unsupported_host:{terminal_host}"
    elif best_valid_rank is not None and best_valid_rank > 1:
        # Candidate evidence needs review before use as a training label.
        status = "bucket_a_ranking"
        detail = f"valid_target_at_rank_{best_valid_rank}:{_host_of(best_valid_url)}"
    else:
        status = "bucket_c_mechanics"
        detail = f"top1_not_verified:{terminal_host or 'empty'}"

    return LiveSiteOutcome(
        id=entry.id, split=entry.split, domain=entry.domain, url=entry.url,
        archetype=entry.archetype, expected_outcome=entry.expected_outcome,
        expected_terminal_host=entry.expected_terminal_host,
        status=status, tier_used=tier_used, gated=gated, gate_type=gate_type,
        total_elements=len(elements), top1_url=top1_url, top1_score=top1_score,
        top1_host=top1_host, resolved_url=resolved_url, terminal_host=terminal_host,
        matched_plugin=matched_plugin, plugin_succeeded=plugin_succeeded,
        best_valid_rank=best_valid_rank, best_valid_url=best_valid_url,
        elapsed_ms=int((time.monotonic() - t0) * 1000), detail=detail,
        hop_trace=hop_trace, gate_host=gate_host, gate_evidence=gate_evidence,
    )


def run_live_suite(
    *,
    splits: list[str],
    corpus_path: Path = DEFAULT_LIVE_CONVOLUTED_PATH,
    use_browser: bool = True,
    record_snapshots: bool = True,
    ledger_path: Path = DEFAULT_LEDGER_PATH,
    max_workers: int = 4,
    limit: int | None = None,
    site_ids: set[str] | None = None,
) -> dict[str, Any]:
    from engine.plugins import PluginRegistry

    entries: list[CorpusEntry] = []
    for sp in splits:
        entries.extend(load_corpus(corpus_path, split=sp, validate=False))
    if site_ids is not None:
        entries = [e for e in entries if e.id in site_ids]
        if not entries or {e.id for e in entries} != site_ids:
            raise ValueError("Select existing site IDs within the requested splits")
    if limit is not None:
        entries = entries[:limit]

    plugins = PluginRegistry()
    plugin_matcher = PluginIndexMatcher()
    recorder = (AttemptLedger(ledger_path) if record_snapshots and any(
        entry.split != "frozen_holdout" for entry in entries
    ) else None)

    browser_solver = None
    if use_browser:
        try:
            from engine.browser_solver import solver_daemon
            browser_solver = solver_daemon
        except Exception:
            browser_solver = None

    outcomes: list[LiveSiteOutcome] = []
    # Run with bounded parallelism (browser daemon is thread-safe/serialized internally).
    workers = min(max_workers, max(1, len(entries)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [
            pool.submit(
                _evaluate_one_site,
                e,
                plugins=plugins,
                plugin_matcher=plugin_matcher,
                recorder=recorder,
                browser_solver=browser_solver,
                use_browser=use_browser,
            )
            for e in entries
        ]
        for f in futs:
            outcomes.append(f.result())

    # Build 4-bucket summary + PluginGapAnalyzer report.
    counts: dict[str, int] = {}
    gap = PluginGapAnalyzer(matcher=plugin_matcher)
    gap_records: list[dict[str, Any]] = []
    for o in outcomes:
        counts[o.status] = counts.get(o.status, 0) + 1
        # Only include exercised providers and confirmed unsupported destinations.
        # A handoff alone gives no evidence of provider health.
        if o.terminal_host and (o.status == "bucket_b_plugin_gap" or o.plugin_succeeded):
            gap_records.append({
                "site_id": o.id,
                "terminal_host": o.terminal_host,
                "resolution_succeeded": o.plugin_succeeded,
                "plugin_matched": bool(o.matched_plugin),
                "plugin_id": o.matched_plugin,
                "error": "" if o.status.startswith("pass_") else o.detail,
            })

    passed = sum(counts.get(k, 0) for k in ("pass_plugin", "pass_direct", "pass_multipart"))
    gated = counts.get("bucket_d_gate", 0)
    dead = counts.get("dead_upstream", 0)
    non_gated_live = max(len(outcomes) - gated - dead, 1)

    return {
        "splits": splits,
        "total": len(outcomes),
        "passed": passed,
        "route_rate": round(passed / max(len(outcomes), 1), 4),
        "direct_hits": counts.get("pass_direct", 0),
        "plugin_results": sum(o.plugin_succeeded for o in outcomes),
        "handoffs_only": sum(o.status == "pass_plugin" and not o.plugin_succeeded for o in outcomes),
        "gated": gated,
        "dead_upstream": dead,
        "non_gated_live": len(outcomes) - gated - dead,
        "non_gated_pass_rate": round(passed / non_gated_live, 4),
        "buckets": counts,
        "plugin_gap": gap.analyze(gap_records),
        "outcomes": [asdict(o) for o in outcomes],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Autonomous live Explore evaluation & 4-bucket triager.")
    parser.add_argument("--splits", nargs="+", default=["train", "val"], choices=["train", "val", "frozen_holdout"])
    parser.add_argument("--no-browser", action="store_true", help="Static HTTP only (skip Clearcote/Camoufox).")
    parser.add_argument("--no-record", action="store_true", help="Disable attempt recording.")
    parser.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER_PATH, help="Local attempt SQLite path.")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)

    report = run_live_suite(
        splits=args.splits,
        use_browser=not args.no_browser,
        record_snapshots=not args.no_record,
        ledger_path=args.ledger,
        max_workers=args.workers,
        limit=args.limit,
    )
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(f"\n=== Live Explore Eval ({', '.join(args.splits)}) ===")
    print(f"Total: {report['total']} | Routes: {report['passed']} | Gated (D): {report['gated']} | Dead: {report['dead_upstream']}")
    print(f"All-site route rate: {report['route_rate']:.1%} | Direct hits: {report['direct_hits']} | Plugin results: {report['plugin_results']} | Handoffs only: {report['handoffs_only']}")
    print(f"Non-Gated Live Route Rate: {report['non_gated_pass_rate'] * 100:.1f}% ({report['passed']}/{report['non_gated_live']})")
    print(f"Buckets: {json.dumps(report['buckets'])}")
    print("\nPer-site outcomes:")
    for o in report["outcomes"]:
        print(f"  [{o['status']:19s}] {o['id']} ({o['domain']}) tier={o['tier_used']} top1={o['top1_score']} ({o['top1_host']}) -> {o['terminal_host']} | {o['detail']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

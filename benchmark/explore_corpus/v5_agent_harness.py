"""MossDL V5 Swarm-Ready Clearcote Agent Harness.

Supports both **automated Clearcote capture** and **agent-interactive
inspection / stepping** to produce validated ``v5_trajectory_v1`` JSONL records:

1. ``capture_url_clearcote(...)`` â€” launches real Clearcote (headless
   Patchright), runs ``engine.button_follower.follow()`` with ``V5HopRecorder``
   attached via ``on_hop``, and converts the recorded hops + terminal outcome
   into a validated ``v5_trajectory_v1`` record.
2. ``inspect_url_clearcote(url)`` & ``step_click_clearcote(url, click_sequence)``
   â€” opens a URL in real Clearcote, extracts the numbered candidate table via
   ``button_follower._CANDIDATES`` (or ``_CANDIDATES_JS``), lets an agent judge
   ``valid`` vs ``decoy`` candidates, executes a click sequence, records the
   resulting final link/download/handoff, and emits a validated
   ``v5_trajectory_v1`` record.

CLI:
  python -m benchmark.explore_corpus.v5_agent_harness --adversarial [--out path.jsonl]
  python -m benchmark.explore_corpus.v5_agent_harness --inspect <url> [--json]
  python -m benchmark.explore_corpus.v5_agent_harness --batch-convoluted <N> --out <path.jsonl>
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
from pathlib import Path
import tempfile
import time
from typing import Any, Awaitable, Callable, Mapping, Sequence
import urllib.parse

import engine.button_follower as button_follower
from engine.button_follower import FollowResult, follow
from engine.plugins import PluginRegistry
from .v5_gates import CaptureGates
from .v5_evidence import ClickEvidence, guarded_click_script, observed_script
from engine.clearcote_manager import get_clearcote_executable
from engine.explore_session import match_dedicated_plugin

from .split_audit import audit_snapshots
from .v5_clearcote_harness import (
    AdversarialFixtureServer,
    SCENARIO_ORDER,
    SCENARIOS,
    ScenarioSpec,
)
from .v5_dataset import (
    VALID_HOP_ACTIONS,
    CaptureShard,
    build_candidate,
    build_hop,
    build_labels,
    build_record,
    build_terminal,
    build_terminal_link,
    format_dataset_summary,
    normalize_href_path_shape,
    summarize_dataset,
    validate_record,
    write_jsonl,
)
from .v5_hop_recorder import V5HopRecorder, compute_temporal_diffs, redact_url

DEFAULT_CONVOLUTED_PATH = Path(__file__).with_name("live_convoluted.json")
DEFAULT_ADVERSARIAL_OUT = Path(".data_factory/v5/v5_adversarial_oracle.jsonl")


def _get_candidates_js(extra_selector: str = "") -> str:
    js = getattr(button_follower, "_CANDIDATES_JS", None) or getattr(button_follower, "_CANDIDATES", None)
    if not isinstance(js, str) or not js.strip():
        raise RuntimeError("engine.button_follower does not expose _CANDIDATES_JS or _CANDIDATES")
    # <li value=2> has a numeric value, which crashes the shared script's text cleanup.
    js = js.replace("|| el.value ||", "|| (typeof el.value === 'string' ? el.value : '') ||")
    return observed_script(js, extra_selector)


def _get_click_candidate_js() -> str:
    js = getattr(button_follower, "_CLICK_CANDIDATE_JS", None)
    if not isinstance(js, str) or not js.strip():
        raise RuntimeError("engine.button_follower does not expose _CLICK_CANDIDATE_JS")
    return js


log = logging.getLogger(__name__)


def _outside_download_managers(executable: Path) -> Path:
    """Run the same binary under another name.

    Download managers such as IDM hook every process called chrome.exe, so they can grab a test download.
    """
    alias = executable.with_name("clearcote_lab.exe")
    if os.name != "nt" or executable.name.lower() != "chrome.exe":
        return executable
    try:
        if alias.exists() and not os.path.samefile(alias, executable):
            alias.unlink()  # left over from an older Clearcote build
        if not alias.exists():
            os.link(executable, alias)
        return alias
    except OSError as exc:
        log.warning("Clearcote alias unavailable, download managers may interfere: %s", exc)
        return executable


def _require_clearcote() -> Path:
    executable = get_clearcote_executable()
    if not executable or not executable.is_file():
        raise RuntimeError(
            "Clearcote executable is required (get_clearcote_executable() returned None or missing file)"
        )
    return _outside_download_managers(executable)


def normalize_hop_action(raw_action: Any) -> str:
    """Map raw ``button_follower`` action strings to canonical ``VALID_HOP_ACTIONS``."""
    s = str(raw_action or "").strip().lower()
    if s in VALID_HOP_ACTIONS:
        return s
    if "click" in s:
        return "click"
    if "wait" in s or "countdown" in s:
        return "wait_countdown"
    if "handoff" in s or "plugin" in s:
        return "handoff"
    return "stop"


def classify_follow_terminal(
    result: FollowResult,
    *,
    payload_info: Mapping[str, Any] | None = None,
) -> tuple[str, list[dict[str, Any]], str]:
    """Map a ``FollowResult`` into ``(terminal_status, terminal_links, notes)``."""
    outcome_low = (result.outcome or "").lower()
    err_low = (result.error or "").lower()

    if result.direct_url:
        info = payload_info or {}
        link = build_terminal_link(
            url=result.direct_url,
            filename=result.filename or info.get("filename"),
            content_type=info.get("content_type"),
            size_bytes=info.get("size_bytes"),
            sha256=info.get("sha256"),
            equivalence_group="primary",
            verified=info.get("verified") is True,
            route_rank=1,
        )
        return ("verified_download" if link["verified"] else "observed_download"), [link], f"captured direct_url (outcome={result.outcome or 'ok'})"

    if result.plugin_provider:
        target = result.final_url or result.start_url
        link = build_terminal_link(
            url=target,
            filename=result.filename,
            equivalence_group="primary",
            verified=False,
            route_rank=1,
        )
        return "provider_handoff", [link], f"plugin handoff: {result.plugin_provider}"

    if "login" in outcome_low or "auth" in outcome_low or "login" in err_low:
        return "login_gate", [], result.outcome or result.error or "login required"

    if result.captcha or outcome_low in {"captcha", "captcha_gate", "verification_gate"}:
        return "captcha_gate", [], result.captcha_evidence or result.outcome or "captcha"

    if result.gated or outcome_low.endswith("_gate"):
        return "blocked_gate", [], result.outcome or "unknown_gate"

    if "budget" in outcome_low or "max_step" in outcome_low or "max_step" in err_low:
        return "budget_exhausted", [], result.error or result.outcome or "hop budget exhausted"

    if result.error:
        return "error", [], str(result.error)

    return "dead_or_empty", [], result.outcome or "no download or handoff reached"


def _recorded_hops_to_v5_hops(
    recorded_hops: Sequence[Mapping[str, Any]],
    *,
    oracle_labeler: Callable[[dict[str, Any], int], dict[str, Any] | None] | None = None,
) -> list[dict[str, Any]]:
    v5_hops: list[dict[str, Any]] = []
    for pos, rh in enumerate(recorded_hops):
        hop_idx = int(rh.get("hop_index", pos))
        raw_cands = rh.get("candidates") or []
        norm_cands = [build_candidate(c, hop_index=hop_idx) for c in raw_cands]
        valid_idx_set = {c["index"] for c in norm_cands}

        chosen = rh.get("chosen_index")
        if chosen is not None and chosen not in valid_idx_set:
            chosen = None

        hop = build_hop(
            hop_index=hop_idx,
            page_url=str(rh.get("page_url_redacted") or ""),
            viewport_height=int(rh.get("viewport_height") or 800),
            action=normalize_hop_action(rh.get("action")),
            chosen_index=chosen,
            outcome=str(rh.get("outcome") or ""),
            candidates=norm_cands,
            labels=None,
            already_normalized=True,
        )
        hop["network_v1"] = rh.get("network_v1", [])
        if oracle_labeler is not None:
            hop["labels"] = oracle_labeler(hop, pos)
        v5_hops.append(hop)
    return v5_hops


async def capture_url_clearcote(
    url: str,
    *,
    site_id: str = "",
    source: str = "v5_agent_harness",
    split: str = "train",
    annotator: str = "clearcote_auto",
    max_hops: int = 6,
    timeout_ms: int = 20000,
    headless: bool = True,
    verification_ms: int = 30000,
    browser: Any | None = None,
    route_guard: Callable[[Any], Any] | None = None,
    oracle_labeler: Callable[[dict[str, Any], int], dict[str, Any] | None] | None = None,
    payload_verifier: Callable[[FollowResult], Mapping[str, Any] | None] | None = None,
    db_path: Path | str | None = None,
) -> dict[str, Any]:
    """Run real Clearcote + ``button_follower.follow()`` on ``url`` and return a ``v5_trajectory_v1`` record."""
    from patchright.async_api import async_playwright

    gates = CaptureGates(verification_ms)
    resolved_site_id = site_id or (redact_url(url)[1] or "unknown_site")
    tmp_dir_ctx = None
    if db_path is None:
        tmp_dir_ctx = tempfile.TemporaryDirectory(prefix="v5_hop_")
        recorder_db = Path(tmp_dir_ctx.name) / "hops.sqlite"
    else:
        recorder_db = Path(db_path)

    t0 = time.perf_counter()
    try:
        recorder = V5HopRecorder(recorder_db)
        attempt_id = recorder.start_attempt(site_id=resolved_site_id, start_url=url)
        on_hop_cb = recorder.make_callback(attempt_id, site_id=resolved_site_id, start_url=url)

        async def _run_with_browser(br: Any) -> tuple[FollowResult, list[dict[str, Any]]]:
            context = await br.new_context(
                accept_downloads=True,
                service_workers="block",
                viewport={"width": 1280, "height": 800},
            )
            try:
                if route_guard is not None:
                    await context.route("**/*", route_guard)
                page = await context.new_page()
                page.set_default_timeout(timeout_ms)
                page.set_default_navigation_timeout(timeout_ms)

                evidence = ClickEvidence(context)
                page.on("download", evidence.observe_download)
                recording_errors = []

                def record(event):
                    try:
                        on_hop_cb({**event, "network_v1": evidence.finish()})
                    except Exception as exc:
                        recording_errors.append(exc)

                follow_kwargs = dict(check_gate=gates, plugins=PluginRegistry(), candidate_script=_get_candidates_js(),
                                     on_before_click=evidence.begin, on_probe=evidence.probe,
                                     max_steps=max_hops, on_hop=record)

                try:
                    async with asyncio.timeout(max(10.0, timeout_ms / 1000 * 1.75)) as deadline:
                        gates.deadline = deadline
                        res = await follow(page, url, **follow_kwargs)
                except asyncio.TimeoutError:
                    res = FollowResult(
                        start_url=url,
                        final_url=getattr(page, "url", "") or url,
                        error=f"timeout after {timeout_ms}ms",
                        outcome="timeout",
                    )
                except Exception as exc:
                    res = FollowResult(
                        start_url=url,
                        final_url=getattr(page, "url", "") or url,
                        error=f"{type(exc).__name__}: {exc}",
                        outcome="error",
                    )

                hops_recorded = recorder.get_attempt_hops(attempt_id)
                if recording_errors:
                    raise RuntimeError("Incomplete hop recording") from recording_errors[0]
                recorder.finish_attempt(attempt_id, outcome=res.outcome or res.error or "")
                return res, hops_recorded
            finally:
                await context.close()

        if browser is not None:
            follow_result, recorded_hops = await _run_with_browser(browser)
        else:
            executable = _require_clearcote()
            async with async_playwright() as driver:
                br = await driver.chromium.launch(chromium_sandbox=True,
                    executable_path=str(executable),
                    headless=headless,
                    args=["--disable-background-networking"],
                )
                try:
                    follow_result, recorded_hops = await _run_with_browser(br)
                finally:
                    await br.close()
    finally:
        if tmp_dir_ctx is not None:
            tmp_dir_ctx.cleanup()

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    v5_hops = _recorded_hops_to_v5_hops(recorded_hops, oracle_labeler=oracle_labeler)
    payload_info = payload_verifier(follow_result) if payload_verifier is not None else None
    t_status, t_links, t_notes = classify_follow_terminal(follow_result, payload_info=payload_info)

    consequential_clicks = sum(1 for h in v5_hops if h["action"] == "click" and h["chosen_index"] is not None)
    terminal = build_terminal(
        status=t_status,
        terminal_links=t_links,
        total_hops=len(v5_hops),
        consequential_clicks=consequential_clicks,
        needed_browser=True,
        notes=" | ".join([t_notes, *gates.events]),
    )
    record = build_record(
        site_id=resolved_site_id,
        source=source,
        split=split,
        start_url=url,
        method_tier="clearcote",
        annotator=annotator,
        hops=v5_hops,
        terminal=terminal,
        elapsed_ms=elapsed_ms,
    )
    errs = validate_record(record)
    if errs:
        raise ValueError(f"Captured record for {resolved_site_id!r} failed validation: {'; '.join(errs)}")
    return record


async def inspect_url_clearcote(
    url: str,
    *,
    timeout_ms: int = 20000,
    verification_ms: int = 30000,
    wait_after_load_ms: int = 1000,
    headless: bool = True,
    browser: Any | None = None,
) -> dict[str, Any]:
    """Open ``url`` in real Clearcote and return a clean numbered candidate table for agent inspection."""
    from patchright.async_api import async_playwright

    cand_js = _get_candidates_js()
    t0 = time.perf_counter()

    async def _run(br: Any) -> dict[str, Any]:
        context = await br.new_context(
            accept_downloads=True,
            service_workers="block",
            viewport={"width": 1280, "height": 800},
        )
        try:
            page = await context.new_page()
            page.set_default_timeout(timeout_ms)
            page.set_default_navigation_timeout(timeout_ms)
            await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            if wait_after_load_ms > 0:
                await page.wait_for_timeout(wait_after_load_ms)

            gates = CaptureGates(verification_ms)
            gate = await gates(page)
            raw_cands = [] if gate else await page.evaluate(cand_js)
            vp = getattr(page, "viewport_size", None) or {"height": 800}
            vp_h = int(vp.get("height") or 800)
            enriched = compute_temporal_diffs(None, raw_cands or [], hop_index=0, viewport_height=vp_h)

            final_url = page.url or url
            url_redacted, _ = redact_url(final_url)
            try:
                title = await page.title()
            except Exception:
                title = ""

            rows: list[dict[str, Any]] = []
            for pos, c in enumerate(enriched):
                idx = int(c.get("index", pos))
                href = str(c.get("href") or "")
                _, h_host = redact_url(href)
                rows.append({
                    "index": idx,
                    "tag": str(c.get("tag") or "").lower(),
                    "text": str(c.get("text") or "")[:200],
                    "context_v1": c.get("context_v1"),
                    "href": redact_url(href)[0],
                    "href_host": h_host,
                    "href_path_shape": normalize_href_path_shape(href),
                    "dom_region": str(c.get("dom_region") or "").lower(),
                    "visible": bool(c.get("visible", False)),
                    "disabled": bool(c.get("disabled", False)),
                    "in_shadow": bool(c.get("in_shadow", False)),
                    "frame_index": int(c.get("frame_index", -1)),
                    "bbox": {
                        "width": c.get("bbox_width"),
                        "height": c.get("bbox_height"),
                        "top": c.get("bbox_top"),
                    },
                    "above_fold": c.get("above_fold"),
                    "newly_appeared": c.get("newly_appeared"),
                    "became_enabled": c.get("became_enabled"),
                    "href_mutated": c.get("href_mutated"),
                    "hop_index": 0,
                })

            return {
                "url": url,
                "final_url": final_url,
                "url_redacted": url_redacted,
                "page_title": title,
                "gate": gate,
                "verification_events": gates.events,
                "viewport_height": vp_h,
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "candidates": rows,
            }
        finally:
            await context.close()

    if browser is not None:
        return await _run(browser)

    executable = _require_clearcote()
    async with async_playwright() as driver:
        br = await driver.chromium.launch(chromium_sandbox=True,
            executable_path=str(executable),
            headless=headless,
            args=["--disable-background-networking"],
        )
        try:
            return await _run(br)
        finally:
            await br.close()


def format_candidate_table(inspection: Mapping[str, Any], *, max_rows: int = 80) -> str:
    """Format ``inspect_url_clearcote()`` output into a clean ASCII table for agents."""
    cands = inspection.get("candidates") or []
    header = (
        f"{'IDX':>3} {'TAG':<6} {'VIS':<3} {'DIS':<3} {'SHD':<3} {'FLD':<3} "
        f"{'BBOX':<15} {'HOST':<22} {'TEXT'}"
    )
    sep = "-" * 105
    lines = [
        f"URL:      {inspection.get('url_redacted') or inspection.get('url', '')}",
        f"Title:    {inspection.get('page_title', '')}",
        f"Gate:     {inspection.get('gate') or 'none'}",
        f"Cands:    {len(cands)} (viewport_h={inspection.get('viewport_height', 800)}, {inspection.get('elapsed_ms', 0)} ms)",
        sep,
        header,
        sep,
    ]
    for c in cands[:max_rows]:
        bbox = c.get("bbox") or {}
        w = bbox.get("width")
        h = bbox.get("height")
        top = bbox.get("top")
        bbox_s = (
            f"{int(round(w))}x{int(round(h))}@{int(round(top))}"
            if isinstance(w, (int, float)) and isinstance(h, (int, float)) and isinstance(top, (int, float))
            else "-"
        )
        vis = "Y" if c.get("visible") else "N"
        dis = "Y" if c.get("disabled") else "N"
        shd = "Y" if c.get("in_shadow") else "N"
        fld = "Y" if c.get("above_fold") is True else ("N" if c.get("above_fold") is False else "-")
        host = str(c.get("href_host") or "-")[:22]
        text = str(c.get("text") or "").replace("\n", " ")[:48]
        lines.append(
            f"{int(c.get('index', 0)):>3} {str(c.get('tag') or ''):<6} {vis:<3} {dis:<3} {shd:<3} {fld:<3} "
            f"{bbox_s:<15} {host:<22} {text}"
        )
    if len(cands) > max_rows:
        lines.append(f"... ({len(cands) - max_rows} more candidates truncated)")
    lines.append(sep)
    return "\n".join(lines)


async def step_click_clearcote(
    url: str,
    click_sequence: Sequence[int],
    *,
    goal: str = "",
    choose: Callable[[int, str, list[dict[str, Any]]], int | None] | None = None,
    observe_page: Callable[[int, str, str], None] | None = None,
    session_verifier: Callable[[FollowResult, Any, Any], Awaitable[Mapping[str, Any] | None]] | None = None,
    max_steps: int = 10,
    follow_popup: bool = False,
    extra_selector: str = "",
    ready_selector: str = "",
    site_id: str = "",
    source: str = "agent_interactive",
    split: str = "train",
    annotator: str = "agent_teacher",
    payload_verifier: Callable[[FollowResult], Mapping[str, Any] | None] | None = None,
    hop_labels: Sequence[Mapping[str, Any] | None] | None = None,
    signals: Any | None = None,
    choose_tab: Callable[[int, list[str]], int | None] | None = None,
    timeout_ms: int = 20000,
    verification_ms: int = 30000,
    settle_ms: int = 1500,
    headless: bool = True,
    browser: Any | None = None,
) -> dict[str, Any]:
    """Replay explicit indices or choose live. Supply goal for pre-click teacher features."""
    from . import v5_signals, v5_teacher
    if goal and (not goal.strip() or choose is None):
        raise ValueError("Goal-aware capture requires live selection")
    if session_verifier is not None and payload_verifier is not None:
        raise ValueError("Choose only one payload verifier")
    if choose is not None and (click_sequence or max_steps < 1):
        raise ValueError("Live selection requires an empty sequence and a positive step budget")
    from patchright.async_api import async_playwright

    cand_js = _get_candidates_js(extra_selector)
    click_js = _get_click_candidate_js()
    resolved_site_id = site_id or (redact_url(url)[1] or "unknown_site")
    t0 = time.perf_counter()

    async def _run(br: Any) -> dict[str, Any]:
        context = await br.new_context(
            accept_downloads=True,
            service_workers="block",
            viewport={"width": 1280, "height": 800},
        )
        evidence = ClickEvidence(context)
        try:
            page = await context.new_page()
            page.set_default_timeout(timeout_ms)
            page.set_default_navigation_timeout(timeout_ms)
            page.on("download", evidence.download)
            if follow_popup:
                context.on("page", lambda tab: tab.on("download", evidence.download))
            from patchright.async_api import Error as BrowserError
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            except BrowserError as exc:
                if not goal:
                    raise
                # Keep transport failures distinct from a rendered gate or a negative.
                failure = build_record(
                    site_id=resolved_site_id, source=source, split=split, start_url=url,
                    method_tier="clearcote", annotator=annotator, hops=[],
                    terminal=build_terminal(status="error", notes=f"navigation: {type(exc).__name__}"),
                    elapsed_ms=(time.perf_counter() - t0) * 1000.0)
                failure.update(goal_v1=goal, disposition_v1="navigation_error")
                return failure
            if settle_ms > 0:
                await page.wait_for_timeout(min(settle_ms, 1200))
                try:  # A pending stylesheet can keep a loaded page unpainted.
                    await page.wait_for_function("document.body && document.body.innerText.trim()", timeout=min(settle_ms * 2, 9000))
                except Exception as exc:
                    gates.events.append(f"first_paint_wait:{type(exc).__name__}")

            v5_hops: list[dict[str, Any]] = []
            prev_raw: list[dict[str, Any]] | None = None

            gates = CaptureGates(verification_ms)
            gate = await gates(page)
            if ready_selector and not gate:
                await page.locator(ready_selector).first.wait_for(state="visible", timeout=timeout_ms)
                gate = await gates(page)
            steps = range(max_steps) if choose is not None else click_sequence
            seen_actions = set()
            reclicks = set()
            chain: list[str] = []
            context.on("request", lambda req: chain.append(req.url)
                       if v5_signals.main_redirect(req) else None)
            repeated = False
            for step_i, click_idx in enumerate(steps):
                if gate or evidence.done.is_set():
                    break
                # Wait out countdowns / autostart timers (reusing button_follower) so
                # ad-wrapped interstitials expose the real Skip / Continue control.
                if goal:
                    await button_follower._wait_countdown(
                        page,
                        max_wait=20.0,
                        found_event=evidence.done,
                        candidate_script=cand_js,
                    )
                    if evidence.done.is_set():
                        break
                    if "github.com/" in (page.url or "") and "/releases" in (page.url or ""):
                        lazy, unloaded = await page.evaluate(v5_signals.LOAD_GITHUB_ASSETS)
                        if unloaded:
                            gates.events.append(f"github_assets_unloaded:{unloaded}/{lazy}")
                vp = getattr(page, "viewport_size", None) or {"height": 800}
                vp_h = int(vp.get("height") or 800)
                page_url_now = page.url or url
                if observe_page is not None:
                    text = await page.evaluate("() => document.body?.innerText.slice(0, 20000) || ''")
                    observe_page(step_i, page_url_now, text)
                if goal:
                    title, raw_cands = await page.evaluate(v5_teacher.teacher_script(cand_js))
                    for _ in range(8):  # placeholder pages reload into the real one
                        if any(c["visible"] for c in raw_cands):
                            break
                        await page.wait_for_timeout(1000)
                        try:
                            title, raw_cands = await page.evaluate(v5_teacher.teacher_script(cand_js))
                        except BrowserError as exc:
                            gates.events.append(f"placeholder_retry:{type(exc).__name__}")
                    page_url_now = page.url or page_url_now
                else:
                    raw_cands = await page.evaluate(cand_js) or []
                enriched = compute_temporal_diffs(prev_raw, raw_cands, hop_index=step_i, viewport_height=vp_h)
                norm_cands = [build_candidate(c, hop_index=step_i) for c in enriched]
                if goal:
                    v5_teacher.enrich(goal, title, page_url_now, vp_h, raw_cands, norm_cands)
                if signals is not None:
                    await signals.look(step_i, page, raw_cands)
                if choose is not None:
                    click_idx = choose(step_i, page_url_now, raw_cands)
                    if click_idx is not None and type(click_idx) is not int:
                        raise ValueError("Live selector returned a non-integer index")
                target = next((c for c in raw_cands if c["index"] == click_idx), None)
                if choose is not None and click_idx is not None and (
                    not target or not target.get("visible") or target.get("disabled")
                ):
                    raise ValueError("Live selector must choose a visible, enabled candidate")
                chosen = target["index"] if target else None
                if goal and chosen is not None:
                    key = v5_teacher.action_key(redact_url(page_url_now)[0], norm_cands, chosen)
                    repeated = key in seen_actions
                    seen_actions.add(key)
                    if repeated:
                        chosen = None
                        target = None
                        gates.events.append("backtrack_loop")
                prior_pages = set(context.pages) if follow_popup else set()
                clicked = False
                if chosen is not None:
                    if signals is not None:
                        await signals.before_click(step_i, page, chosen)
                    chain.clear()
                    evidence.begin()
                    if choose is None:
                        clicked = bool(await page.evaluate(click_js, chosen))
                    else:
                        identity = {k: target[k] for k in ("tag", "id", "href", "text", "frame_index", "in_shadow")}
                        clicked = bool(await page.evaluate(
                            guarded_click_script(cand_js, click_js), [chosen, identity, page_url_now]))
                    if clicked and settle_ms > 0:
                        try:
                            await asyncio.wait_for(evidence.done.wait(), timeout=settle_ms / 1000.0)
                        except asyncio.TimeoutError:
                            pass
                        if goal and not evidence.done.is_set():
                            timer = await v5_signals.wait_for_timer(page, evidence.done)
                            if timer and signals is not None:
                                signals.steps[step_i]["timer"] = timer

                network = evidence.finish()
                step_outcome = "clicked" if clicked else "click_missed"
                if evidence.done.is_set():
                    step_outcome = "download_captured"
                elif choose is not None and not clicked:
                    step_outcome = "candidate_changed" if target else "stopped"
                    chosen = None
                    gates.events.append(step_outcome)
                labels_i = hop_labels[step_i] if (hop_labels is not None and step_i < len(hop_labels)) else None
                v5_hops.append(
                    build_hop(
                        hop_index=step_i,
                        page_url=page_url_now,
                        viewport_height=vp_h,
                        action="click" if chosen is not None else "stop",
                        chosen_index=chosen,
                        outcome=step_outcome,
                        candidates=norm_cands,
                        labels=labels_i,
                        already_normalized=True,
                    )
                )
                v5_hops[-1]["network_v1"] = network
                if goal:
                    v5_hops[-1]["goal_v1"] = goal
                prev_raw = [dict(c) for c in raw_cands]
                new_tabs = [tab for tab in context.pages if tab not in prior_pages] if follow_popup and clicked else []
                if signals is not None and clicked:
                    await signals.after_click(step_i, context, page, page_url_now, (target or {}).get("href"),
                                              new_tabs, evidence.file, chain)
                if evidence.done.is_set() or (choose is not None and not clicked):
                    break
                if follow_popup and clicked:
                    opened = set(new_tabs) if choose_tab else set(context.pages) - prior_pages
                    host = urllib.parse.urlsplit((target or {}).get("href") or "").hostname
                    if len(opened) == 1 and host and urllib.parse.urlsplit(next(iter(opened)).url).hostname == host:
                        page = opened.pop()
                        await page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)
                    elif opened:
                        gates.events.append("unmatched_popup")
                        if choose_tab is not None:
                            pick = choose_tab(step_i, [tab.url for tab in new_tabs])
                            if pick is not None:
                                page = new_tabs[pick]
                                await page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)
                            elif goal and page.url == page_url_now and key not in reclicks:
                                # The first click only opened another tab. Allow one repeat.
                                reclicks.add(key)
                                seen_actions.discard(key)
                            for tab in new_tabs:
                                if tab is not page:
                                    await tab.close()
                gate = await gates(page)

            final_url = page.url or url
            captured_dl = evidence.file
            if evidence.done.is_set() and captured_dl.get("url"):
                result = FollowResult(start_url=url, direct_url=captured_dl["url"],
                                      filename=captured_dl.get("filename"), outcome="download_captured")
                if session_verifier is not None:
                    proof = await session_verifier(result, context, page)
                else:
                    proof = payload_verifier(result) if payload_verifier else None
                info = {**captured_dl, **(proof or {})}
                t_status, t_links, t_notes = classify_follow_terminal(result, payload_info=info)
            elif gate:
                t_status, t_links, t_notes = classify_follow_terminal(
                    FollowResult(start_url=url, gated=True, outcome=gate))
            else:
                provider = match_dedicated_plugin(PluginRegistry(), final_url)
                if provider:
                    t_status = "provider_handoff"
                    t_links = [
                        build_terminal_link(
                            url=final_url,
                            equivalence_group="primary",
                            verified=False,
                            route_rank=1,
                        )
                    ]
                    t_notes = f"agent click sequence reached dedicated plugin provider: {provider}"
                elif choose is not None and len(v5_hops) == max_steps and v5_hops[-1]["action"] == "click":
                    t_status, t_links, t_notes = "budget_exhausted", [], "live selection reached its step limit"
                else:
                    t_status = "dead_or_empty"
                    t_links = []
                    t_notes = "click sequence finished without file download or provider handoff"

            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            clicks = sum(1 for h in v5_hops if h["action"] == "click" and h["chosen_index"] is not None)
            terminal = build_terminal(
                status=t_status,
                terminal_links=t_links,
                total_hops=len(v5_hops),
                consequential_clicks=clicks,
                needed_browser=True,
                notes=" | ".join([t_notes, *gates.events]),
            )
            record = build_record(
                site_id=resolved_site_id,
                source=source,
                split=split,
                start_url=url,
                method_tier="clearcote",
                annotator=annotator,
                hops=v5_hops,
                terminal=terminal,
                elapsed_ms=elapsed_ms,
            )
            if goal:
                record["goal_v1"] = goal
                record["disposition_v1"] = v5_teacher.disposition(
                    record, repeated=repeated, exhausted=clicks >= max_steps)
            errs = validate_record(record)
            if errs:
                raise ValueError(f"Interactive record failed validation: {'; '.join(errs)}")
            return record
        finally:
            try:
                await evidence.drain()
            finally:
                await context.close()

    if browser is not None:
        return await _run(browser)

    executable = _require_clearcote()
    async with async_playwright() as driver:
        br = await driver.chromium.launch(chromium_sandbox=True,
            executable_path=str(executable),
            headless=headless,
            args=["--disable-background-networking"],
        )
        try:
            return await _run(br)
        finally:
            await br.close()


def adversarial_oracle_labeler(scenario_name: str) -> Callable[[dict[str, Any], int], dict[str, Any] | None]:
    """Return a deterministic oracle labeler for the 4 ``v5_clearcote_harness`` scenarios."""

    def _label(hop: dict[str, Any], _pos: int) -> dict[str, Any] | None:
        cands = hop.get("candidates") or []
        if not cands:
            return None

        valid: list[int] = []
        decoy: list[int] = []
        unknown: list[int] = []
        ranks: dict[str, int] = {}

        if scenario_name == "countdown_decoy":
            for c in cands:
                idx = int(c["index"])
                eid = str(c.get("element_id") or "").lower()
                txt = str(c.get("text") or "").lower()
                path = str(c.get("href_path_shape") or "").lower()
                if eid == "fake-ad-cta" or "ad-redirect" in path or "fast download now" in txt:
                    decoy.append(idx)
                elif eid == "real-dl" or "download file" in txt or "preparing download" in txt:
                    valid.append(idx)
                    ranks[str(idx)] = 1
                else:
                    unknown.append(idx)

        elif scenario_name == "accordion_mirrors":
            mirror_indices: list[tuple[int, int]] = []
            toggle_indices: list[int] = []
            for c in cands:
                idx = int(c["index"])
                eid = str(c.get("element_id") or "").lower()
                txt = str(c.get("text") or "").lower()
                path = str(c.get("href_path_shape") or "").lower()
                if eid == "mirror-1" or "mirror 1" in txt:
                    mirror_indices.append((1, idx))
                elif eid == "mirror-2" or "mirror 2" in txt:
                    mirror_indices.append((2, idx))
                elif "/files/modpack-v2.zip" in path:
                    mirror_indices.append((len(mirror_indices) + 1, idx))
                elif eid == "show-mirrors" or "show download mirrors" in txt:
                    toggle_indices.append(idx)
                else:
                    unknown.append(idx)

            if mirror_indices:
                for rk, idx in sorted(mirror_indices):
                    valid.append(idx)
                    ranks[str(idx)] = rk
                # Once mirrors are expanded, the already-opened toggle is no longer the next step.
                unknown.extend(toggle_indices)
            else:
                for idx in toggle_indices:
                    valid.append(idx)
                    ranks[str(idx)] = 1

        elif scenario_name == "shadow_href_mutate":
            ready_links: list[int] = []
            gen_btns: list[int] = []
            waiting_links: list[int] = []
            for c in cands:
                idx = int(c["index"])
                eid = str(c.get("element_id") or "").lower()
                txt = str(c.get("text") or "").lower()
                path = str(c.get("href_path_shape") or "").lower()
                if "/files/shadow-payload.zip" in path or "download ready" in txt:
                    ready_links.append(idx)
                elif eid == "gen-link" or "generate download link" in txt:
                    gen_btns.append(idx)
                elif eid == "shadow-dl" or "waiting" in txt:
                    waiting_links.append(idx)
                else:
                    unknown.append(idx)

            if ready_links:
                for idx in ready_links:
                    valid.append(idx)
                    ranks[str(idx)] = 1
                unknown.extend(gen_btns)
                unknown.extend(waiting_links)
            else:
                for idx in gen_btns:
                    valid.append(idx)
                    ranks[str(idx)] = 1
                decoy.extend(waiting_links)

        elif scenario_name == "captcha_gate":
            for c in cands:
                unknown.append(int(c["index"]))

        else:
            return None

        return build_labels(
            valid_indices=valid,
            decoy_indices=decoy,
            unknown_indices=unknown,
            candidate_ranks=ranks if ranks else None,
        )

    return _label


async def export_adversarial_dataset(
    *,
    scenarios: Sequence[str] | None = None,
    out_path: Path | str | None = None,
    headless: bool = True,
) -> list[dict[str, Any]]:
    """Run all 4 ``v5_clearcote_harness`` fixtures in Clearcote and export oracle-labeled ``v5_trajectory_v1``."""
    from patchright.async_api import async_playwright

    selected_names = list(scenarios) if scenarios is not None else list(SCENARIO_ORDER)
    specs: list[ScenarioSpec] = [SCENARIOS[n] for n in selected_names]
    executable = _require_clearcote()
    records: list[dict[str, Any]] = []

    with AdversarialFixtureServer() as server:
        origin = server.origin

        async def _route_guard(route: Any) -> None:
            req_url = route.request.url
            if req_url == origin or req_url.startswith(origin + "/"):
                await route.continue_()
            else:
                await route.abort()

        def _make_verifier(spec: ScenarioSpec) -> Callable[[FollowResult], Mapping[str, Any] | None]:
            def _verify(res: FollowResult) -> Mapping[str, Any] | None:
                if not res.direct_url:
                    return None
                parsed = urllib.parse.urlsplit(res.direct_url)
                payload = server.payloads.get(parsed.path)
                if payload is None or not res.direct_url.startswith(origin + "/"):
                    return {"verified": False}
                return {
                    "filename": payload.filename,
                    "content_type": payload.content_type,
                    "size_bytes": len(payload.content),
                    "sha256": payload.sha256,
                    "verified": parsed.path == spec.expected_payload_path,
                }

            return _verify

        async with async_playwright() as driver:
            browser = await driver.chromium.launch(chromium_sandbox=True,
                executable_path=str(executable),
                headless=headless,
                args=["--disable-background-networking"],
            )
            try:
                for spec in specs:
                    rec = await capture_url_clearcote(
                        server.url_for(spec.route_path),
                        site_id=f"adversarial_{spec.name}",
                        source="v5_clearcote_harness",
                        split="development",
                        annotator="harness_oracle",
                        verification_ms=0,
                        max_hops=6,
                        timeout_ms=15000,
                        browser=browser,
                        route_guard=_route_guard,
                        oracle_labeler=adversarial_oracle_labeler(spec.name),
                        payload_verifier=_make_verifier(spec),
                    )
                    records.append(rec)
            finally:
                await browser.close()

    if out_path is not None:
        write_jsonl(out_path, records, validate=True)
    return records


def select_split_safe_convoluted_train_sites(
    limit: int,
    *,
    catalog_path: Path = DEFAULT_CONVOLUTED_PATH,
) -> list[dict[str, Any]]:
    """Return up to ``limit`` train-only sites from ``live_convoluted.json`` verified via ``split_audit``."""
    from scripts.data_factory.store import extract_root_domain

    raw = json.loads(catalog_path.read_text(encoding="utf-8"))
    if limit <= 0:
        return []
    sites = raw.get("sites") or []
    audit = audit_snapshots()

    selected: list[dict[str, Any]] = []
    for row in sites:
        if row.get("split") != "train":
            continue
        sid = str(row.get("id") or "").strip()
        domain = str(row.get("domain") or "").strip().lower()
        if not sid or not domain or not row.get("url"):
            continue
        if sid in audit.blocked_train_ids:
            continue
        if extract_root_domain(domain) in audit.blocked_roots:
            continue
        selected.append(row)
        if len(selected) >= max(0, int(limit)):
            break
    return selected


async def batch_capture_convoluted(
    limit: int,
    out_path: Path | str,
    *,
    max_hops: int = 6,
    timeout_ms: int = 15000,
    verification_ms: int = 30000,
    concurrency: int = 3,
    headless: bool = True,
) -> list[dict[str, Any]]:
    """Run ``limit`` split-safe ``live_convoluted.json`` train URLs through Clearcote capture."""
    from patchright.async_api import async_playwright

    sites = select_split_safe_convoluted_train_sites(limit)
    executable = _require_clearcote()
    sem = asyncio.Semaphore(max(1, int(concurrency)))

    async with async_playwright() as driver:
        browser = await driver.chromium.launch(chromium_sandbox=True,
            executable_path=str(executable),
            headless=headless,
            args=["--disable-background-networking"],
        )
        try:
            async def _run_one(idx: int, row: dict[str, Any]) -> dict[str, Any]:
                async with sem:
                    rec = await capture_url_clearcote(
                        str(row["url"]),
                        site_id=str(row["id"]),
                        source="live_convoluted",
                        split="train",
                        annotator="clearcote_auto",
                        verification_ms=verification_ms,
                        max_hops=max_hops,
                        timeout_ms=timeout_ms,
                        browser=browser,
                    )
                    shard.append(rec)
                    term = rec["terminal"]["status"]
                    hops = len(rec["hops"])
                    cands = sum(len(h["candidates"]) for h in rec["hops"])
                    print(
                        f"[{idx + 1}/{len(sites)}] {row['id']} ({row['domain']}): "
                        f"status={term} hops={hops} cands={cands} ({rec['elapsed_ms']:.0f}ms)",
                        flush=True,
                    )
                    return rec

            with CaptureShard(out_path) as shard:
                async with asyncio.TaskGroup() as group:
                    tasks = [group.create_task(_run_one(i, row)) for i, row in enumerate(sites)]
            records = [task.result() for task in tasks]
        finally:
            await browser.close()

    return records


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="MossDL V5 Swarm-Ready Clearcote Agent Harness (v5_trajectory_v1)."
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--adversarial",
        action="store_true",
        help="Run all 4 v5_clearcote_harness fixtures with oracle labels and export v5_trajectory_v1 JSONL.",
    )
    mode.add_argument(
        "--inspect",
        metavar="URL",
        help="Open URL in real Clearcote and print the numbered candidate table for agent inspection.",
    )
    mode.add_argument(
        "--batch-convoluted",
        type=int,
        metavar="N",
        help="Run N split-safe live_convoluted.json train URLs through Clearcote capture.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Output JSONL path (required for --batch-convoluted; optional for --adversarial).",
    )
    parser.add_argument("--max-hops", type=int, default=6, help="Max follower hops per URL (default: 6).")
    parser.add_argument("--timeout-ms", type=int, default=20000, help="Navigation timeout in ms (default: 20000).")
    parser.add_argument("--json", action="store_true", help="Emit JSON output for --inspect or --adversarial.")
    parser.add_argument("--verification-ms", type=int, default=30000, help="Shared verification budget per capture (0 disables).")
    parser.add_argument("--headed", action="store_true", help="Show the browser for manual verification.")
    args = parser.parse_args(argv)

    if args.adversarial:
        out_path = args.out or DEFAULT_ADVERSARIAL_OUT
        records = asyncio.run(export_adversarial_dataset(out_path=out_path))
        summary = summarize_dataset(records)
        if args.json:
            print(json.dumps({"out": str(out_path), "summary": summary}, indent=2))
        else:
            print(format_dataset_summary(summary))
            print(f"Wrote {len(records)} validated records to {out_path}")
        return 0

    if args.inspect:
        inspection = asyncio.run(inspect_url_clearcote(args.inspect, timeout_ms=args.timeout_ms,
                                                       verification_ms=args.verification_ms, headless=not args.headed))
        if args.json:
            print(json.dumps(inspection, indent=2))
        else:
            print(format_candidate_table(inspection))
        return 0

    if args.batch_convoluted is not None:
        if args.out is None:
            parser.error("--batch-convoluted requires --out <path.jsonl>")
        records = asyncio.run(
            batch_capture_convoluted(
                args.batch_convoluted,
                args.out,
                max_hops=args.max_hops,
                verification_ms=args.verification_ms,
                headless=not args.headed,
                timeout_ms=args.timeout_ms,
            )
        )
        summary = summarize_dataset(records)
        print(format_dataset_summary(summary))
        print(f"Wrote {len(records)} validated records to {args.out}")
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

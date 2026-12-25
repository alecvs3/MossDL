"""Phase 2: Tiered parallel safe HTTP route probing for Explore.

Checks the top 3–4 safe GET link candidates in parallel using lightweight ranged
HTTP probes (<= 3 s, bounded per-host concurrency) to:
  1. Immediately prune dead/404/deleted links before the user clicks.
  2. Promote direct binary files with verified filename, size, and range info.
  3. Reveal final hoster domains behind site redirect wrappers so mirror ranking
     (`explore_mirror_choice`) uses real host terms.

Hard guardrails (reuses `explore_voi.is_safe_http_peek_target` unconditionally):
  - Never probes POST forms, JS-only buttons, login/auth/token/one-time URLs,
    ads/chrome, or quota-limited free hosters (`free_download.quota == "limited"`).
  - Never launches a headless browser speculatively.
  - Every skipped candidate logs its disqualifying reason in structured telemetry.
"""
from __future__ import annotations

import os
import re
import threading
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any, Sequence

from . import http_client
from .explore_mirror_choice import host_terms, recognised
from .explore_voi import is_safe_http_peek_target
from .file_classifier import classify_file
from .file_types import base_mime
from .page_state_detector import detect_bot_and_waf
from .telemetry import telemetry_bus

DEFAULT_MAX_PROBES = 4
DEFAULT_MAX_PER_HOST = 2
DEFAULT_TIMEOUT_S = 3.0
_SOFT_404_RE = re.compile(
    r"(?:file\s+(?:not\s+found|was\s+deleted|has\s+been\s+deleted|no\s+longer\s+(?:exists|available))|"
    r"404\s+not\s+found|this\s+link\s+has\s+expired|item\s+not\s+available)",
    re.I,
)
_CD_FILENAME_RE = re.compile(r"""filename\*?=(?:UTF-8''|["']?)([^"';\r\n]+)""", re.I)
_CONTENT_RANGE_TOTAL_RE = re.compile(r"/(\d+)\s*$")
_NON_BINARY_MIMES = frozenset({
    "", "text/html", "application/xhtml+xml", "text/plain",
    "application/json", "application/xml", "text/xml", "text/css",
    "application/javascript", "text/javascript",
})


@dataclass(frozen=True)
class RouteProbeResult:
    element_id: str
    url: str
    final_url: str
    status: int
    outcome: str  # "direct_file" | "dead" | "redirected_host" | "needs_browser" | "page" | "error"
    filename: str = ""
    size_bytes: int | None = None
    accept_ranges: bool = False
    final_host: str = ""
    reason: str = ""


def is_enabled(explicit: bool | None = None) -> bool:
    if explicit is not None:
        return bool(explicit)
    return os.environ.get("MOSSDL_PARALLEL_ROUTE_PROBE", "").strip().lower() in {"1", "true", "yes", "on"}


def _format_size_short(size_bytes: int) -> str:
    val = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024.0
    return f"{size_bytes} B"


def _candidate_dict(elem: Any) -> dict[str, Any]:
    return {
        "tag": getattr(elem, "tag", "a"),
        "method": getattr(elem, "method", "GET"),
        "url": getattr(elem, "target_url", ""),
        "target_url": getattr(elem, "target_url", ""),
        "is_chrome": bool(getattr(elem, "is_chrome", False)),
        "is_ad": False,
    }


def _check_probe_eligibility(elem: Any, visited_urls: set[str]) -> tuple[bool, str]:
    if not getattr(elem, "followable", True):
        return False, "already_unfollowable"
    if getattr(elem, "is_chrome", False):
        return False, "chrome_element"
    ok, reason = is_safe_http_peek_target(_candidate_dict(elem), visited_urls)
    if not ok:
        return False, reason
    url = str(getattr(elem, "target_url", "") or "")
    host = (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")
    if not host:
        return False, "missing_host"
    # Never speculatively probe free-quota-limited hosters (e.g. ddownload, rapidgator, 1fichier).
    terms = host_terms(host)
    if terms and str(terms.get("quota") or "").lower() == "limited":
        return False, "quota_limited_host"
    mirror_host = str(getattr(elem, "mirror_host", "") or "").lower().removeprefix("www.")
    if mirror_host:
        m_terms = host_terms(mirror_host)
        if m_terms and str(m_terms.get("quota") or "").lower() == "limited":
            return False, "quota_limited_mirror_host"
    return True, "ok"


def _parse_size(headers: dict[str, str], status: int) -> tuple[int | None, bool]:
    accept_ranges = "bytes" in str(headers.get("accept-ranges") or "").lower() or status == 206
    cr = str(headers.get("content-range") or "")
    m = _CONTENT_RANGE_TOTAL_RE.search(cr)
    if m:
        return int(m.group(1)), True
    cl = str(headers.get("content-length") or "").strip()
    if cl.isdigit():
        val = int(cl)
        if status == 200 and val > 0:
            return val, accept_ranges
    return None, accept_ranges


def _probe_one(elem: Any, page_url: str, timeout: float) -> RouteProbeResult:
    url = str(getattr(elem, "target_url", "") or "")
    eid = str(getattr(elem, "id", "") or "")
    orig_host = (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")
    headers = {"Range": "bytes=0-1023"}
    if page_url:
        headers["Referer"] = page_url
    try:
        resp = http_client.request(
            "GET", url, headers=headers, timeout=timeout,
            allow_redirects=True, stream=True,
        )
    except Exception as exc:
        return RouteProbeResult(eid, url, url, 0, "error", final_host=orig_host, reason=f"{type(exc).__name__}: {exc}"[:120])

    try:
        status = int(getattr(resp, "status", 0) or 0)
        final_url = str(getattr(resp, "url", "") or url)
        final_host = (urllib.parse.urlsplit(final_url).hostname or orig_host).lower().removeprefix("www.")
        hdrs = {str(k).lower(): str(v) for k, v in (getattr(resp, "headers", None) or {}).items()}
        chunk = b""
        try:
            for part in resp.iter_content(chunk_size=2048):
                chunk += part
                if len(chunk) >= 2048:
                    break
        except Exception:
            pass
    finally:
        try:
            resp.close()
        except Exception:
            pass

    if status in {404, 410, 451}:
        return RouteProbeResult(eid, url, final_url, status, "dead", final_host=final_host, reason=f"http_{status}")

    mime = base_mime(hdrs.get("content-type", ""))
    cd = hdrs.get("content-disposition", "")
    cd_match = _CD_FILENAME_RE.search(cd)
    cd_name = urllib.parse.unquote(cd_match.group(1).strip()) if cd_match else ""
    size_bytes, accept_ranges = _parse_size(hdrs, status)

    if status in {200, 206} and (
        "attachment" in cd.lower()
        or bool(cd_name)
        or (mime and mime not in _NON_BINARY_MIMES and not mime.startswith("image/"))
    ):
        fname = cd_name or urllib.parse.unquote(urllib.parse.urlsplit(final_url).path.rsplit("/", 1)[-1])
        return RouteProbeResult(
            eid, url, final_url, status, "direct_file",
            filename=fname, size_bytes=size_bytes, accept_ranges=accept_ranges,
            final_host=final_host, reason=mime or "attachment",
        )

    snippet = chunk.decode("utf-8", "replace")
    if status in {401, 403, 429, 503}:
        signals, _ = detect_bot_and_waf(status, hdrs, snippet)
        if signals:
            return RouteProbeResult(eid, url, final_url, status, "needs_browser", final_host=final_host, reason=",".join(signals[:3]))
        return RouteProbeResult(eid, url, final_url, status, "page", final_host=final_host, reason=f"http_{status}")

    if status == 200 and mime in {"text/html", "application/xhtml+xml"} and _SOFT_404_RE.search(snippet):
        return RouteProbeResult(eid, url, final_url, status, "dead", final_host=final_host, reason="soft_404")

    if final_host and final_host != orig_host and recognised(final_host):
        return RouteProbeResult(eid, url, final_url, status, "redirected_host", final_host=final_host, reason=f"redirect_to_{final_host}")

    return RouteProbeResult(eid, url, final_url, status, "page", final_host=final_host, reason="alive_html")


def probe_top_routes(
    elements: list[Any],
    page_url: str,
    *,
    max_probes: int = DEFAULT_MAX_PROBES,
    max_per_host: int = DEFAULT_MAX_PER_HOST,
    timeout: float = DEFAULT_TIMEOUT_S,
    enabled: bool | None = None,
) -> list[RouteProbeResult]:
    """Probe the top safe GET candidates in parallel and apply verified signals to `elements` in-place."""
    if not is_enabled(enabled) or not elements:
        return []

    visited = {page_url.split("#")[0].strip()} if page_url else set()
    ranked = sorted(elements, key=lambda e: int(getattr(e, "score", 0) or 0), reverse=True)
    selected: list[Any] = []
    skipped: list[dict[str, str]] = []
    seen_urls: set[str] = set()

    for elem in ranked[: max_probes * 3]:
        if len(selected) >= max_probes:
            break
        u = str(getattr(elem, "target_url", "") or "").strip()
        if not u or u in seen_urls:
            continue
        ok, reason = _check_probe_eligibility(elem, visited)
        if not ok:
            skipped.append({"url": u[:120], "reason": reason})
            continue
        seen_urls.add(u)
        selected.append(elem)

    if skipped:
        telemetry_bus.record(
            level="DEBUG",
            subsystem="engine:explore",
            tier="engine",
            message=f"[ROUTE_PROBE_SKIPPED] Skipped {len(skipped)} candidate(s) from speculative HTTP probe",
            context={"page_url": page_url[:160], "skipped": skipped[:8]},
        )

    if not selected:
        return []

    host_locks: dict[str, threading.Semaphore] = {}
    lock_guard = threading.Lock()

    def _run_guarded(elem: Any) -> RouteProbeResult:
        host = (urllib.parse.urlsplit(str(getattr(elem, "target_url", ""))).hostname or "").lower()
        with lock_guard:
            sem = host_locks.setdefault(host, threading.Semaphore(max(1, max_per_host)))
        with sem:
            return _probe_one(elem, page_url, timeout)

    by_id = {str(getattr(e, "id", "")): e for e in selected}
    results: list[RouteProbeResult] = []
    with ThreadPoolExecutor(max_workers=min(max_probes, len(selected)), thread_name_prefix="route-probe") as pool:
        futs = [pool.submit(_run_guarded, elem) for elem in selected]
        for fut in as_completed(futs):
            res = fut.result()
            results.append(res)
            elem = by_id.get(res.element_id)
            if elem is None:
                continue
            if res.outcome == "dead":
                elem.followable = False
                elem.unfollowable_reason = f"dead_link:{res.reason}"
                elem.score = min(int(getattr(elem, "score", 0) or 0), 5)
                elem.category = "secondary"
                elem.is_best = False
            elif res.outcome == "direct_file":
                if res.filename and not getattr(elem, "filename_hint", ""):
                    elem.filename_hint = res.filename
                if res.size_bytes and not getattr(elem, "size_hint", ""):
                    elem.size_hint = _format_size_short(res.size_bytes)
                if res.filename:
                    classified = classify_file(filename=res.filename, source_url=res.final_url)
                    if classified and classified.category and classified.category != "other":
                        elem.file_kind = classified.category
                elem.category = "high_utility"
                elem.score = max(int(getattr(elem, "score", 0) or 0), 92)
            elif res.outcome == "redirected_host" and res.final_host:
                elem.mirror_host = res.final_host
                terms = host_terms(res.final_host)
                if terms:
                    elem.host_terms = terms

    telemetry_bus.record(
        level="INFO",
        subsystem="engine:explore",
        tier="engine",
        message=f"[ROUTE_PROBE_SUMMARY] Probed {len(results)} safe route(s) on {page_url[:100]}",
        context={
            "page_url": page_url[:160],
            "outcomes": {r.outcome: sum(1 for x in results if x.outcome == r.outcome) for r in results},
        },
    )
    return results

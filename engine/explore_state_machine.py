"""Unified dynamic resolution state machine for Explore v2.

Classifies every hop target into a canonical `PageStateKind`, computes
confidence margins to detect JS-hydrated or ambiguous static pages, and runs
bounded multi-hop dynamic resolution with any-hop plugin/media interception.
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from .dom_cleaner import DomCleaner
from .element_scorer import ElementScorer, MatrixElement
from .explore_session import DEDICATED_PLUGIN_EXCLUDED, HopSession, match_dedicated_plugin
from .shortlink_resolver import _DIRECT_FILE_EXTENSIONS
from .telemetry import telemetry_bus

_HTML_LIKE_MIME_RE = re.compile(r"^(?:text/html|application/xhtml\+xml|application/xml|text/xml|text/plain)\b", re.I)
_CONTENT_DISP_FILENAME_RE = re.compile(r'filename\*?=(?:UTF-8\'\')?"?([^";\r\n]+)"?', re.I)
_BOT_GATE_RE = re.compile(
    r"(just a moment\.\.\.|cf-browser-verification|cf-turnstile|challenges\.cloudflare\.com|"
    r"ddos-guard|checking your browser before accessing|are you a robot|verify you are human|"
    r"prove your humanity|hcaptcha\.com/1/api\.js|g-recaptcha|px-captcha|datadome)",
    re.I,
)
_WAITING_RE = re.compile(
    r"(please wait\s*\d*|wait\s+\d+\s*(?:s|sec|secs|seconds)|generating\s+(?:your\s+)?download\s+link|"
    r"countdown|data-(?:delay|timer|countdown))",
    re.I,
)


class PageStateKind(str, Enum):
    DIRECT_FILE = "direct_file"
    PLUGIN_HOST = "plugin_host"
    MEDIA_HOST = "media_host"
    BOT_GATE = "bot_gate"
    WAITING_PAGE = "waiting_page"
    INTERMEDIATE_LINKS = "intermediate_links"
    DEAD_END = "dead_end"


@dataclass
class HopClassification:
    kind: PageStateKind
    url: str
    reason: str
    provider: str | None = None
    filename: str | None = None
    signals: list[str] = field(default_factory=list)
    confidence: dict[str, Any] = field(default_factory=dict)


@dataclass
class DynamicResolutionResult:
    terminal_kind: PageStateKind
    final_url: str
    provider: str | None
    session: HopSession
    hops: list[dict[str, Any]]
    escalation_needed: bool
    reason: str = ""
    classification: HopClassification | None = None


def _direct_file_from_headers(headers: dict[str, str] | None, url: str) -> tuple[bool, str]:
    lower = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    disp, ctype = lower.get("content-disposition", ""), lower.get("content-type", "").strip()
    if ctype.lower().split(";", 1)[0] in {"text/html", "application/xhtml+xml"}:
        return False, ""
    if "attachment" not in disp.lower() and (not ctype or _HTML_LIKE_MIME_RE.search(ctype)):
        return False, ""
    match = _CONTENT_DISP_FILENAME_RE.search(disp)
    filename = urllib.parse.unquote(match.group(1).strip()) if match else ""
    if not filename:
        filename = urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]).strip() or "download"
    return True, filename


def _has_direct_extension(url: str) -> bool:
    path = urllib.parse.urlsplit(url or "").path.lower()
    return any(path.endswith(ext) for ext in _DIRECT_FILE_EXTENSIONS)


def compute_confidence_margin(items: list[MatrixElement], *, has_scripts: bool = False) -> dict[str, Any]:
    """Compute top/runner-up score margin and whether static ranking is low-confidence."""
    # A high-scoring gallery preview says nothing about whether JS has
    # exposed a download. Keep it visible, but exclude it from confidence.
    non_chrome = [it for it in (items or []) if not getattr(it, "is_chrome", False)
                  and getattr(it, "payload_role", "") != "page_media"
                  and getattr(it, "file_kind", "") not in {"pictures", "checksums"}]
    ranked = sorted(non_chrome, key=lambda it: int(getattr(it, "score", 0)), reverse=True)
    top_score = int(getattr(ranked[0], "score", 0)) if ranked else 0
    runner_up_score = int(getattr(ranked[1], "score", 0)) if len(ranked) > 1 else 0
    margin = (top_score - runner_up_score) if len(ranked) > 1 else top_score

    has_real_download = any(
        bool(getattr(it, "multipart_format", None))
        or ElementScorer.is_storage_host(getattr(it, "host", "") or ElementScorer.extract_host(getattr(it, "target_url", "") or ""))
        or _has_direct_extension(getattr(it, "target_url", "") or "")
        or (not getattr(it, "followable", True) and getattr(it, "file_kind", "other") not in ("other", "pictures"))
        or int(getattr(it, "score", 0)) >= 80
        for it in ranked
    )
    interactive_controls = sum(1 for it in ranked if getattr(it, "tag", "") in ("button", "form"))
    flat_interactive = (
        len(ranked) >= 2 and margin <= 5 and any(getattr(it, "tag", "") in ("button", "form") for it in ranked[:2])
    )
    low_confidence = not has_real_download and (bool(ranked) or has_scripts) and (top_score < 65 or flat_interactive)
    return {
        "top_score": top_score,
        "runner_up_score": runner_up_score,
        "margin": margin,
        "has_real_download": has_real_download,
        "interactive_controls": interactive_controls,
        "low_confidence": low_confidence,
    }


def _emit(classification: HopClassification) -> HopClassification:
    telemetry_bus.record(
        level="INFO",
        subsystem="engine:explore_state",
        message=f"[EXPLORE_STATE] {classification.kind.value} ({classification.reason}): {classification.url}",
        context={"url": classification.url, "kind": classification.kind.value, "reason": classification.reason, "provider": classification.provider, "signals": classification.signals},
        tier="engine",
    )
    return classification


def classify_hop_target(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    html: str = "",
    cleaner: Any = None,
    plugins: Any = None,
    media_extractor: Any = None,
    ranked_items: list[MatrixElement] | None = None,
    status: int | None = None,
) -> HopClassification:
    """Classify a hop target URL/response into a `PageStateKind` with structured telemetry."""
    is_direct, filename = _direct_file_from_headers(headers, url)
    if is_direct:
        return _emit(HopClassification(PageStateKind.DIRECT_FILE, url, "direct_file_headers", filename=filename))

    provider = match_dedicated_plugin(plugins, url)
    if provider:
        return _emit(HopClassification(PageStateKind.PLUGIN_HOST, url, f"plugin_match:{provider}", provider=provider))

    if media_extractor is not None and getattr(media_extractor, "available", False):
        can_handle = getattr(media_extractor, "can_handle", None)
        if callable(can_handle):
            try:
                if can_handle(url):
                    return _emit(HopClassification(PageStateKind.MEDIA_HOST, url, "media_extractor_match", provider="media"))
            except Exception as exc:
                telemetry_bus.record(level="DEBUG", subsystem="engine:explore_state", message=f"[EXPLORE_STATE] media_check_error: {exc}", context={"url": url, "error": str(exc)}, tier="engine")

    if not html and not headers and _has_direct_extension(url):
        leaf = urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]).strip() or "download"
        return _emit(HopClassification(PageStateKind.DIRECT_FILE, url, "direct_file_extension", filename=leaf))

    lower_hdrs = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    signals: list[str] = []
    if status in (401, 403, 429, 503):
        signals.append(f"http_{status}")
    if lower_hdrs.get("cf-mitigated", "").lower() == "challenge":
        signals.append("cf_mitigated_header")
    if "x-datadome" in lower_hdrs or "datadome" in lower_hdrs.get("server", "").lower():
        signals.append("datadome_header")
    if "x-px-blocked" in lower_hdrs:
        signals.append("perimeterx_header")
    sample = (html or "")[:40000]
    if sample and _BOT_GATE_RE.search(sample):
        signals.append("bot_gate_body")
    if signals:
        return _emit(HopClassification(PageStateKind.BOT_GATE, url, "bot_gate_detected", signals=signals))

    parsed_cleaner = cleaner
    if parsed_cleaner is None and html:
        parsed_cleaner = DomCleaner(base_url=url)
        parsed_cleaner.feed(html)
        parsed_cleaner.close()

    if (parsed_cleaner is not None and getattr(parsed_cleaner, "has_countdown_timer", False)) or (sample and _WAITING_RE.search(sample)):
        return _emit(HopClassification(PageStateKind.WAITING_PAGE, url, "countdown_or_wait_detected", signals=["countdown_timer"]))

    confidence = compute_confidence_margin(ranked_items or [], has_scripts=bool(re.search(r"<script\b", sample, re.I)))
    if ranked_items and any(getattr(it, "followable", False) or getattr(it, "file_kind", "other") != "other" for it in ranked_items):
        return _emit(HopClassification(PageStateKind.INTERMEDIATE_LINKS, url, "ranked_links_present", confidence=confidence))
    if parsed_cleaner is not None and getattr(parsed_cleaner, "elements", None):
        return _emit(HopClassification(PageStateKind.INTERMEDIATE_LINKS, url, "dom_elements_present", confidence=confidence))

    return _emit(HopClassification(PageStateKind.DEAD_END, url, "no_actionable_target", confidence=confidence))


async def resolve_chain_dynamic(
    start_url: str,
    *,
    session: HopSession | None = None,
    resolver: Any = None,
    plugins: Any = None,
    media_extractor: Any = None,
    max_hops: int = 8,
    method: str = "GET",
    form_data: dict[str, str] | None = None,
) -> DynamicResolutionResult:
    """Run bounded multi-hop dynamic resolution with session continuity and plugin/media interception."""
    active_session = session or HopSession()
    if active_session.has_visited(start_url, method=method, form_data=form_data):
        active_session.record_hop(start_url, start_url, "loop_detected", PageStateKind.DEAD_END.value)
        return DynamicResolutionResult(PageStateKind.DEAD_END, start_url, None, active_session, list(active_session.hops), False, "loop_detected")

    initial = classify_hop_target(start_url, plugins=plugins, media_extractor=media_extractor)
    if initial.kind in (PageStateKind.PLUGIN_HOST, PageStateKind.MEDIA_HOST, PageStateKind.DIRECT_FILE) and method.upper() != "POST":
        active_session.mark_visited(start_url, method=method, form_data=form_data)
        active_session.record_hop(start_url, start_url, initial.reason, initial.kind.value, detail={"provider": initial.provider})
        return DynamicResolutionResult(initial.kind, start_url, initial.provider, active_session, list(active_session.hops), False, initial.reason, initial)

    if resolver is None:
        from .shortlink_resolver import RecursiveShortlinkResolver
        resolver = RecursiveShortlinkResolver(max_hops=max_hops, plugins=plugins, session=active_session)

    final_url, resolver_hops = await resolver.resolve_chain(
        start_url, max_hops=max_hops, method=method, form_data=form_data, plugins=plugins, session=active_session,
    )

    hit_gate = False
    for h in resolver_hops:
        if h.captcha_encountered or h.strategy in ("captcha_failed", "http_fetch_error"):
            hit_gate = True
        state_label = (
            PageStateKind.PLUGIN_HOST.value if h.strategy == "plugin_handoff"
            else PageStateKind.BOT_GATE.value if (h.captcha_encountered or h.strategy == "captcha_failed")
            else PageStateKind.INTERMEDIATE_LINKS.value
        )
        if not any(e.get("input_url") == h.input_url and e.get("output_url") == h.output_url and e.get("strategy") == h.strategy for e in active_session.hops):
            active_session.record_hop(h.input_url, h.output_url, h.strategy, state_label, detail={"plugin_provider": getattr(h, "plugin_provider", None), "error": h.error})

    if active_session.cookies_for(final_url):
        active_session.sync_to_clearance_cache(final_url)

    final_cls = classify_hop_target(final_url, plugins=plugins, media_extractor=media_extractor)
    if hit_gate and final_cls.kind not in (PageStateKind.PLUGIN_HOST, PageStateKind.MEDIA_HOST, PageStateKind.DIRECT_FILE):
        final_cls = HopClassification(PageStateKind.BOT_GATE, final_url, "resolver_hit_gate", signals=["resolver_gate"])

    escalation_needed = final_cls.kind in (PageStateKind.BOT_GATE, PageStateKind.WAITING_PAGE)
    return DynamicResolutionResult(final_cls.kind, final_url, final_cls.provider, active_session, list(active_session.hops), escalation_needed, final_cls.reason, final_cls)


__all__ = [
    "DEDICATED_PLUGIN_EXCLUDED",
    "DynamicResolutionResult",
    "HopClassification",
    "PageStateKind",
    "classify_hop_target",
    "compute_confidence_margin",
    "match_dedicated_plugin",
    "resolve_chain_dynamic",
]

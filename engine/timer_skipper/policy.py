"""Decision policy, static shortcut extraction, and browser orchestrator."""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass
from typing import Any, Mapping

from ..telemetry import telemetry_bus
from ..page_state_detector import live_meta_tags
from ..timer_detector import TimerClassification, TimerDetector
from .cache import HostTimerCache
from .scripts import (
    build_fastforward_script,
    build_keepalive_script,
    build_mutation_wait_script,
)

_META_REFRESH_URL_RE = re.compile(
    r'<meta\s+[^>]*http-equiv=["\']?refresh["\']?[^>]*content=["\']?\s*\d+\s*;\s*url\s*=\s*([^"\'>\s]+)',
    re.IGNORECASE,
)
_DATA_REDIRECT_RE = re.compile(
    r'data-(?:href|redirect|url|download-url)=["\']([^"\']+)["\']',
    re.IGNORECASE,
)
_SERVER_REJECTION_TEXT_RE = re.compile(
    r"\b(?:link\s+(?:has\s+)?expired|expired\s+(?:link|token|session)|"
    r"invalid\s+(?:token|session|request|download\s+link)|too\s+fast|"
    r"wait\s+before\s+(?:downloading|retrying)|robot\s+check\s+did\s+not\s+go\s+through)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SkipDecision:
    """Why the skipper will or will not attempt client-side acceleration."""

    should_attempt: bool
    strategy: str  # "static_redirect" | "fast_forward" | "keepalive_wait" | "wait_only"
    reason: str
    classification: TimerClassification
    static_url: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "should_attempt": self.should_attempt,
            "strategy": self.strategy,
            "reason": self.reason,
            "static_url": self.static_url,
            "classification": self.classification.to_dict(),
        }


@dataclass(frozen=True)
class SkipOutcome:
    """Result of running a browser timer skip attempt."""

    unlocked: bool
    strategy: str
    reason: str
    fallback_required: bool
    static_url: str | None = None


def _safe_http_url(candidate: str, base_url: str = "") -> str | None:
    cleaned = (candidate or "").strip().strip("'\"")
    if not cleaned or cleaned.startswith("#"):
        return None
    lower = cleaned.lower()
    if lower.startswith(("javascript:", "data:", "vbscript:", "mailto:")):
        return None
    resolved = urllib.parse.urljoin(base_url, cleaned) if base_url else cleaned
    parsed = urllib.parse.urlsplit(resolved)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return resolved


def extract_static_redirect(html: str | None, base_url: str = "") -> str | None:
    """L1: Extract a concrete redirect URL embedded in meta refresh or data attrs."""
    if not html:
        return None
    meta = _META_REFRESH_URL_RE.search(live_meta_tags(html))
    if meta:
        url = _safe_http_url(meta.group(1), base_url)
        if url:
            return url
    for m in _DATA_REDIRECT_RE.finditer(html):
        url = _safe_http_url(m.group(1), base_url)
        if url:
            return url
    return None


def is_server_rejection(body: str | None, status: int | None = None) -> tuple[bool, str]:
    """Detect whether a response indicates a server-side timer/token rejection."""
    if status in {403, 429, 509}:
        return True, f"http_{status}"
    if not body:
        return False, ""
    if '"reload":1' in body.replace(" ", "").lower() or '"reload":true' in body.replace(" ", "").lower():
        return True, "json_reload"
    match = _SERVER_REJECTION_TEXT_RE.search(body)
    if match:
        return True, f"text:{match.group(0).lower()[:40]}"
    return False, ""


class TimerSkipper:
    """Coordinates classification, anti-bot gating, fast-forward, and fallback."""

    def __init__(
        self,
        cache: HostTimerCache | None = None,
        *,
        speed_factor: int = 20,
        max_wall_ms: int = 2000,
    ) -> None:
        self.cache = cache if cache is not None else HostTimerCache()
        self.speed_factor = speed_factor
        self.max_wall_ms = max_wall_ms

    def decide(
        self,
        *,
        url: str,
        html: str | None,
        headers: Mapping[str, str] | None = None,
        allow_fast_forward: bool = True,
    ) -> SkipDecision:
        """Produce a logged, non-silent skip decision for one page."""
        classification = TimerDetector.classify_page(html, headers)
        host_mode = self.cache.get_mode(url)

        if classification.anti_bot_marker:
            decision = SkipDecision(
                should_attempt=False,
                strategy="wait_only",
                reason=f"anti_bot:{classification.anti_bot_marker}",
                classification=classification,
            )
        elif host_mode == "server_enforced":
            decision = SkipDecision(
                should_attempt=False,
                strategy="keepalive_wait",
                reason="host_cache:server_enforced",
                classification=classification,
            )
        elif classification.enforcement in {"server_hard", "server_signed"}:
            decision = SkipDecision(
                should_attempt=False,
                strategy="keepalive_wait",
                reason=classification.disqualifier or classification.enforcement,
                classification=classification,
            )
        else:
            static_url = extract_static_redirect(html, url)
            if static_url and classification.has_timer:
                decision = SkipDecision(
                    should_attempt=True,
                    strategy="static_redirect",
                    reason="meta_or_data_redirect",
                    classification=classification,
                    static_url=static_url,
                )
            elif allow_fast_forward and classification.can_fast_forward:
                decision = SkipDecision(
                    should_attempt=True,
                    strategy="fast_forward",
                    reason="client_likely_no_antibot",
                    classification=classification,
                )
            else:
                decision = SkipDecision(
                    should_attempt=False,
                    strategy="keepalive_wait",
                    reason=classification.disqualifier or "fast_forward_disabled",
                    classification=classification,
                )

        telemetry_bus.record(
            level="INFO",
            subsystem="engine:timer_skipper",
            message=f"[TIMER_CLASSIFY] {decision.strategy} ({decision.reason})",
            context={"url": url, **decision.to_dict()},
            tier="engine",
        )
        return decision

    async def attempt_browser_skip(
        self,
        page: Any,
        decision: SkipDecision,
        *,
        url: str = "",
        mutation_timeout_ms: int | None = None,
    ) -> SkipOutcome:
        """Apply safe L0 keep-alive and, when gated on, L2 clock + L3 observer."""
        target_url = url or str(getattr(page, "url", "") or "")
        if decision.strategy == "wait_only":
            return SkipOutcome(False, decision.strategy, decision.reason, fallback_required=True)

        # L0 keep-alive is safe on non-anti-bot pages.
        try:
            await page.evaluate(build_keepalive_script())
        except Exception as exc:
            telemetry_bus.record(
                level="WARN",
                subsystem="engine:timer_skipper",
                message="[TIMER_KEEPALIVE_ERROR]",
                context={"url": target_url, "error": type(exc).__name__},
                tier="engine",
            )

        if decision.strategy == "static_redirect" and decision.static_url:
            return SkipOutcome(
                unlocked=True,
                strategy="static_redirect",
                reason=decision.reason,
                fallback_required=False,
                static_url=decision.static_url,
            )

        if not decision.should_attempt or decision.strategy != "fast_forward":
            return SkipOutcome(False, decision.strategy, decision.reason, fallback_required=True)

        wall_ms = mutation_timeout_ms if mutation_timeout_ms is not None else self.max_wall_ms
        unlocked = False
        reason = "not_started"
        try:
            await page.evaluate(
                build_fastforward_script(
                    speed_factor=self.speed_factor,
                    max_wall_ms=wall_ms,
                )
            )
            res = await page.evaluate(build_mutation_wait_script(timeout_ms=wall_ms))
            if isinstance(res, dict):
                unlocked = bool(res.get("unlocked"))
                reason = str(res.get("reason") or "unknown")
        except Exception as exc:
            reason = f"error:{type(exc).__name__}"
        finally:
            try:
                await page.evaluate("() => { if (window.__mossdlTimerRestore) window.__mossdlTimerRestore(); }")
            except Exception:
                pass

        telemetry_bus.record(
            level="INFO",
            subsystem="engine:timer_skipper",
            message=f"[TIMER_SKIP_OUTCOME] unlocked={unlocked} reason={reason}",
            context={"url": target_url, "unlocked": unlocked, "reason": reason},
            tier="engine",
        )
        return SkipOutcome(
            unlocked=unlocked,
            strategy="fast_forward",
            reason=reason,
            fallback_required=not unlocked,
        )

    def record_outcome(
        self,
        url: str,
        *,
        succeeded: bool,
        body: str | None = None,
        status: int | None = None,
        reason: str = "",
    ) -> None:
        """Feed post-click/post-POST verification back into the host TTL cache."""
        rejected, rej_reason = is_server_rejection(body, status)
        if rejected or not succeeded:
            self.cache.record_rejection(url, reason=rej_reason or reason or "failed")
        else:
            self.cache.record_success(url, reason=reason or "unlocked")

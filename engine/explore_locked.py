"""Explore's side of a locked section: the row that stands for it, and what following that row returns."""
from __future__ import annotations

import hashlib
import urllib.parse
from typing import Any, Callable

from .element_scorer import ElementScorer, MatrixElement
from .explore_captcha import progress_sink
from .locked_section import (CHECKS_OFF, NEEDS_PASSWORD, NOT_PASSED, NOTHING_NEW, LockedSection, SectionVisit, _log, address_of,
                             locked_sections, new_links_only, split_address)


def is_locked_section(url: str) -> bool:
    return bool(split_address(url)[1])


def locked_rows(html: str, url: str) -> list[MatrixElement]:
    return [_row(section, url) for section in locked_sections(html)]


def _row(section: LockedSection, page: str) -> MatrixElement:
    address = address_of(page, section)
    return MatrixElement(
        id=hashlib.sha256(address.encode()).hexdigest()[:16], tag="a", target_url=address, host=ElementScorer.extract_host(page),
        text=f"{section.heading} ({'locked, needs a password' if section.password else 'locked, opens after a check'})",
        score=70 if section.known else 60, category="high_utility", dom_region="main",
        followable=not section.password, unfollowable_reason=NEEDS_PASSWORD if section.password else None)


def has_known_section(html: str) -> bool:
    """The page's own check belongs to a locked part of it, so the page itself is not behind a check."""
    return any(section.known for section in locked_sections(html))


def open_section(url: str, solver: Any, may_pass: bool, rank: Callable[[str, str], list[MatrixElement]], **render: Any) -> dict[str, Any]:
    """The links behind the section, or why it stays closed. It is tried once: a repeat meets the same check."""
    page, key = split_address(url)
    if not may_pass or solver is None:
        _log("checks_off" if not may_pass else "no_browser", page)
        return _result(url, page, [], CHECKS_OFF if not may_pass else NOT_PASSED)
    visit = SectionVisit(key)
    if sink := progress_sink.get():
        sink("solver_queued", {})
    try:
        opened = solver.render_page_sync(page, timeout_seconds=visit.seconds + 20, visit=visit, **render)
    except Exception as exc:
        _log("browser_failed", page, error=type(exc).__name__, detail=str(exc)[:200])
        return _result(url, page, [], NOT_PASSED)
    finally:
        if sink:
            sink("solver_retry", {})
    seen = visit.recorded
    final = str(opened.get("final_url") or page)
    html = new_links_only(str(opened.get("html") or ""), final, seen["before"]) if seen["opened"] else ""
    links = rank(html, final) if html else []
    return _result(url, page, links, None if links else NOTHING_NEW if seen["opened"] else NOT_PASSED, str(opened.get("title") or ""),
                   gated=not seen["opened"])


def _result(url: str, page: str, links: list[MatrixElement], problem: str | None, title: str = "", gated: bool = True) -> dict[str, Any]:
    gated = gated and bool(problem)
    return {
        "url": url, "title": title or urllib.parse.urlsplit(page).netloc, "favicon": "", "total_elements": len(links), "ads_stripped": 0,
        "used_headless": True, "has_countdown_timer": False, "tier_used": "locked_section",
        "outcome": "gated_captcha" if gated else "ok" if links else "no_assets", "stage_errors": {}, "bot_signals": [], "gated": gated,
        **({"gate_type": "captcha_gate", "verification_url": page, "verification_tried": True} if gated else {}),
        "terminal": not links, "terminal_reason": problem, "elements": [link.to_dict() for link in links],
    }

"""Downloads: when a link opens a page instead of a file, press through that page once, or stop with the reason."""
from __future__ import annotations

import asyncio
import urllib.parse
from typing import Any

from . import route_http
from .errors import NeedsUser
from .telemetry import telemetry_bus

# Each visit can cost a CAPTCHA, so a download gets one repeat before the user is asked.
MAX_CHECKS = 2
FOLLOW_SECONDS = 90.0
_KEY = "page_checks"


def _used(task: Any) -> int:
    """Checks spent since the download last received data."""
    spent = (task.browser_context or {}).get(_KEY) or {}
    return int(spent.get("count") or 0) if int(spent.get("bytes") or 0) >= int(task.completed_bytes or 0) else 0


def may_check(task: Any) -> bool:
    return _used(task) < MAX_CHECKS


def reset(task: Any) -> None:
    """The user asked for another try."""
    task.browser_context = {k: v for k, v in (task.browser_context or {}).items() if k != _KEY}


def note(store: Any, task: Any, hops: list[Any]) -> None:
    if any(hop.strategy == "captcha_solved" for hop in hops):
        task.browser_context = {**(task.browser_context or {}),
                                _KEY: {"count": _used(task) + 1, "bytes": int(task.completed_bytes or 0)}}
        store.save(task)


def _stop(url: str, reason: str) -> NeedsUser:
    host = urllib.parse.urlsplit(url).hostname or "this site"
    telemetry_bus.record(level="WARN", subsystem="engine:resolve", tier="engine",
                         message=f"[PAGE_NOT_PASSED] {host}: {reason}", context={"url": url, "reason": reason})
    return NeedsUser(f"{host} opens a page, not the file, and {reason}. Open it in Explore to continue",
                     "browser_handoff", {"url": url, "reason": reason, "can_show_page": True})


async def press_through(task: Any, url: str, hops: list[Any], found_on: str, solver: Any = None, service: Any = None) -> str | None:
    """The address behind the page the link chain ended on, or None if the chain did not end on one.

    With `service`, the other parts of a package behind the page are added as downloads too."""
    last = hops[-1] if hops else None
    if last is None:
        return None
    if last.strategy == "captcha_failed" or (last.strategy == "loop_detected" and any(h.captcha_encountered for h in hops)):
        raise _stop(task.source_url, "its check could not be passed" if may_check(task)
                    else f"passing its check {MAX_CHECKS} times did not lead to the download")
    if last.strategy != "page_needs_press":
        return None
    if solver is None:
        from .browser_solver import solver_daemon as solver
    from .explore_auth import ExploreAuth
    result = await asyncio.to_thread(
        solver.follow_download_sync, url, timeout_seconds=FOLLOW_SECONDS,
        initial_cookies=ExploreAuth().playwright_cookies(url) or None,  # the check passed a moment ago
        referer=route_http.source_referer(found_on, url))
    target = result.get("direct_url") or (result.get("final_url") if result.get("plugin_provider") else "")
    if target:
        if service is not None:
            from .followed_parts import add_others
            if several := await add_others(service, task, url, result):
                raise _stop(url, several)
        return str(target)
    check = "it asks for another check" if any(h.captcha_encountered for h in hops) else "it has a CAPTCHA before the file"
    raise _stop(url, check if result.get("captcha")
                else f"pressing its buttons did not lead to the file ({result.get('error') or 'no download started'})")

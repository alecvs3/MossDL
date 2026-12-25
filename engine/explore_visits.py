"""Followed links whose next page belongs to the same visit.

Following a form can end on a page that only opens with the cookies its answer set. The window asks for that page in a
separate call, so the visit waits here for it. It is found again only by the same step (from the followed address to the
page it ended on) over the same route, and never reaches the shared clearance cache.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict

from .explore_session import HopSession
from .http_client import _current_route
from .telemetry import telemetry_bus

KEEP_SECONDS = 15 * 60
MAX_VISITS = 16
_visits: OrderedDict[tuple[str, str, str], tuple[float, HopSession]] = OrderedDict()
_lock = threading.Lock()


def _key(followed: str, page: str) -> tuple[str, str, str]:
    return followed.split("#")[0].strip(), page.split("#")[0].strip(), _current_route()


def keep_visit(followed: str, page: str, visit: HopSession) -> None:
    names = sorted({cookie.name for cookie in visit.jar})
    if not names:
        return
    with _lock:
        _visits[_key(followed, page)] = (time.monotonic(), visit)
        _visits.move_to_end(_key(followed, page))
        while len(_visits) > MAX_VISITS:
            _visits.popitem(last=False)
    _log("kept for the next page", page, len(names))


def visit_for(followed: str, page: str) -> HopSession | None:
    """The visit that led from `followed` to `page`, if there was one a moment ago."""
    if not followed:
        return None
    with _lock:
        since, visit = _visits.get(_key(followed, page), (0.0, None))
        if visit is not None and time.monotonic() - since > KEEP_SECONDS:
            del _visits[_key(followed, page)]
            visit = None
    if visit is not None:
        _log("continued", page, len(visit.jar))
    return visit


def cookies_for(followed: str, page: str) -> dict[str, str]:
    """Cookies from a kept HopSession matching `(followed, page)` or ending at `page` on this route."""
    visit = visit_for(followed, page) if followed else None
    if visit is None and page:
        clean_page = page.split("#")[0].strip()
        route = _current_route()
        now = time.monotonic()
        with _lock:
            for (_, kept_page, kept_route), (since, candidate) in reversed(list(_visits.items())):
                if kept_page == clean_page and kept_route == route and now - since <= KEEP_SECONDS:
                    visit = candidate
                    break
    if visit is None or not getattr(visit, "jar", None):
        return {}
    return {str(c.name): str(c.value) for c in visit.jar if getattr(c, "name", None) and c.value is not None}


def _log(outcome: str, page: str, cookies: int) -> None:
    telemetry_bus.record(level="INFO", subsystem="engine:explore", tier="engine", message=f"[VISIT] {outcome}",
                         context={"page": page.split("?")[0][:160], "cookies": cookies})

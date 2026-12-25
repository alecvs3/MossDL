"""Runs an Explore search for a described file, with progress and a way to stop it."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Any, Callable
from urllib.parse import urlsplit

from .explore_auth import ExploreAuth, resolve_effective_auth
from .explore_search import PickUnavailable, _log, find_file

MAX_REQUEST = 300
MAX_PAGE_SOLVES = 3  # CAPTCHAs one search may solve after its start page
_running: dict[str, threading.Event] = {}
_lock = threading.Lock()


def request_text(service: Any, params: dict[str, Any]) -> str:
    """The request to use, or "" when there is none or the feature is off."""
    text = " ".join(str(params.get("request") or "").split())[:MAX_REQUEST]
    if text and not service._ui_settings()["general"].get("exploreRequest", False):
        _log("request_ignored", why="setting_off")
        return ""
    return text


def page_auth(start: str, page: str, raw_auth: dict[str, Any] | None, start_auth: ExploreAuth, secrets: Any) -> ExploreAuth:
    """Sign-in details for a page the search opens: the start page's only on its own origin, else that site's saved ones."""
    a, b = urlsplit(start), urlsplit(page)
    if (a.scheme, a.netloc.lower()) == (b.scheme, b.netloc.lower()):
        return start_auth
    use_saved = bool((raw_auth or {}).get("use_saved", True))
    return resolve_effective_auth(page, {"use_saved": use_saved}, secrets)


class SolveBudget:
    """At most three automatic CAPTCHA attempts on the pages a search opens, and only one per site."""

    def __init__(self) -> None:
        self.hosts: set[str] = set()

    def __call__(self, host: str) -> bool:
        why = "site_already_tried" if host in self.hosts else "limit_reached" if len(self.hosts) >= MAX_PAGE_SOLVES else ""
        if why:
            _log("captcha_not_attempted", host=host, why=why)
            return False
        self.hosts.add(host)
        _log("captcha_attempt", host=host, number=len(self.hosts))
        return True


@contextmanager
def _stoppable(search_id: str):
    stop = threading.Event()
    if search_id:
        with _lock:
            _running[search_id] = stop
    try:
        yield stop
    finally:
        if search_id:
            with _lock:
                _running.pop(search_id, None)


def cancel_search(search_id: str) -> dict[str, bool]:
    with _lock:
        stop = _running.get(search_id)
    if stop is None:
        _log("cancel_ignored", why="not_running")
        return {"cancelled": False}
    stop.set()
    return {"cancelled": True}


def search_page(
    service: Any,
    request: str,
    url: str,
    crawl_start: Callable[[], dict[str, Any]],
    crawl_page: Callable[[str], dict[str, Any]],
    search_id: str = "",
) -> dict[str, Any]:
    """Both may solve a CAPTCHA as the settings allow; `crawl_page` within a `SolveBudget`."""
    start: dict[str, Any] = {}

    def crawl(page: str, is_start: bool) -> dict[str, Any]:
        if not is_start:
            return crawl_page(page)
        start.update(crawl_start())
        return start

    def progress(state: dict[str, Any]) -> None:
        if search_id:
            payload = {"request_id": search_id, "step": "search", **state}
            service._loop.call_soon_threadsafe(service.events.emit, "ExploreSolverProgress", None, payload)

    with _stoppable(search_id) as stop:
        try:
            return find_file(request, url, crawl, cancelled=stop.is_set, on_progress=progress)
        except PickUnavailable as exc:
            if not start:
                raise
            _log("pick_unavailable", error=str(exc))
            return {**start, "pick_unavailable": "The file picker did not answer."}

"""FileDitch's browser check, run by the page itself in the app's browser, then the link its own buttons ask for.

Nothing here solves or imitates the check. After it, the page gets the file address with a request to its own
address (`{"ok": true, "u": ...}`) when Download or "Copy download link" is used. That answer is taken, not
what is written in the page, so an advert's script cannot put its own link in its place.
"""
from __future__ import annotations

import asyncio
import time
import urllib.parse
from typing import Any

from . import route_http
from .dom_cleaner import is_ad_domain
from .providers.cyberdrop_hosts import FileditchProvider
from .telemetry import telemetry_bus

_DOWNLOAD, _COPY = "a.btn-main[download]", "button.btn-dlcopy"
_PRESS_EVERY, _PRESSES = 8.0, 3
_NO_BUTTON_AFTER = 4.0
_NEXT = "Open the page in Explore to try inside MossDL; your own browser is the last resort"

handles = FileditchProvider.match


def _log(event: str, url: str, level: str = "INFO", **context: Any) -> None:
    telemetry_bus.record(level=level, subsystem="engine:captcha", tier="engine",
                         message=f"[FILEDITCH_PAGE] {event}", context={"url": url, **context})


def _page_address(url: str) -> tuple[str, str]:
    parts = urllib.parse.urlsplit(url)
    return (parts.hostname or "").lower(), urllib.parse.unquote(parts.path)


class _Watch:
    """What one visit learned from the network: the file address, and whether the check was passed."""

    def __init__(self) -> None:
        self.link = ""
        self.passed_at = 0.0

    async def on_response(self, page: Any, response: Any) -> None:
        request = response.request
        if request.frame != page.main_frame or _page_address(response.url) != _page_address(page.url):
            return
        if request.method == "POST" and request.resource_type == "document" and response.status == 200:
            self.passed_at = time.monotonic()  # the check sends its answer as a form, and the real page comes back
        elif request.method == "GET" and request.resource_type in {"fetch", "xhr"}:
            try:
                said = await response.json()
            except Exception as exc:  # the page moved on, or this request was not for the link
                _log("answer_unreadable", page.url, "DEBUG", error=type(exc).__name__)
                return
            found = said.get("u") if isinstance(said, dict) and said.get("ok") is True else None
            if isinstance(found, str) and found.startswith("https://") and not is_ad_domain(found):
                self.link = found
            else:
                _log("link_refused", page.url, "WARN", status=response.status)


async def _press(page: Any, count: int) -> None:
    """Use the page's own controls. Focusing Download readies its link; the copy control asks again."""
    target = page.locator(_DOWNLOAD if count == 0 else _COPY).first
    if count == 0:
        await target.focus(timeout=3000)
    else:
        await target.dispatch_event("click", timeout=3000)  # not a mouse click: adverts lie over the page


async def _await_link(page: Any, watch: _Watch, seconds: float) -> str:
    """The reason no link came, or "" once `watch.link` is set."""
    deadline = time.monotonic() + seconds
    presses, pressed_at = 0, 0.0
    while time.monotonic() < deadline:
        if watch.link:
            return ""
        now = time.monotonic()
        try:
            shown = await page.locator(_DOWNLOAD).count()
            if shown and presses < _PRESSES and now - pressed_at >= _PRESS_EVERY:
                pressed_at, presses = now, presses + 1
                await _press(page, presses - 1)
            elif not shown and watch.passed_at and now - watch.passed_at >= _NO_BUTTON_AFTER:
                return "FileDitch cannot reach this file: its page shows no Download button. It may be removed"
        except Exception as exc:  # the page is replacing itself; look again
            _log("page_changing", page.url, "DEBUG", error=type(exc).__name__)
        await asyncio.sleep(0.25)
    if presses:
        return "FileDitch's Download button gave no file link"
    return "FileDitch's browser check did not finish in MossDL's browser"


async def solve(daemon: Any, url: str, timeout_seconds: float, initial_cookies: dict[str, str] | None,
                task_id: str | None) -> dict[str, Any]:
    """The same answer shape as `BrowserSolverDaemon.solve_challenge_sync`, with `direct_url`."""
    from .browser_solver import _ad_blocker, list_verdicts
    browser, engine_name = await daemon._ensure_browser(task_id)
    daemon._notify_stage(task_id, "browser_context", {"engine": engine_name})
    ctx = await browser.new_context(viewport={"width": 1280, "height": 720}, accept_downloads=False,
                                    proxy=route_http.playwright_proxy())
    try:
        if initial_cookies:
            host = urllib.parse.urlsplit(url).hostname or ""
            await ctx.add_cookies([{"name": str(k), "value": str(v), "domain": host, "path": "/"}
                                   for k, v in initial_cookies.items()])
        page = await ctx.new_page()

        async def close_popup(other: Any) -> None:
            if other != page:
                await other.close()

        ctx.on("page", close_popup)
        blocker = _ad_blocker()
        listed = list_verdicts(page, blocker, url) if blocker is not None else None
        may_send = route_http.request_check()

        async def filter_route(route: Any) -> None:
            request = route.request
            if not await may_send() or is_ad_domain(request.url) or (listed is not None and await listed(request)):
                await route.abort()
                return
            await route.continue_()

        await ctx.route("**/*", filter_route)
        watch = _Watch()
        page.on("response", lambda response: watch.on_response(page, response))
        started = time.monotonic()
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=timeout_seconds * 1000)
            why = await _await_link(page, watch, timeout_seconds - (time.monotonic() - started))
        except Exception as exc:
            why = f"MossDL's browser could not open FileDitch's page ({type(exc).__name__})"
        if why:
            _log("no_link", url, "WARN", reason=why, check_passed=bool(watch.passed_at), engine=engine_name)
            return {"success": False, "engine": engine_name, "error": f"{why}. {_NEXT}"}
        _log("link_found", url, seconds=round(time.monotonic() - started, 1), engine=engine_name)
        return {"success": True, "engine": engine_name, "direct_url": watch.link, "url": page.url,
                "cookies": {c["name"]: c["value"] for c in await ctx.cookies(watch.link)},
                "user_agent": await page.evaluate("navigator.userAgent")}
    finally:
        await ctx.close()

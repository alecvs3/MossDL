"""MegaUp: file page -> download page behind a Cloudflare check -> short wait -> file server.

The clearance for that check covers the whole host, so the engine's package coordinator solves it
once and every other part of a split archive reuses it. This module never starts a browser itself.
"""
from __future__ import annotations

import html
import re
import urllib.parse
from typing import Any

from .. import http_client
from ..button_follower import is_file_response
from ..errors import NeedsCaptcha, NeedsUser, ProviderMappedError
from ..models import ResolvedItem
from ..reliability import has_html_prefix
from ..telemetry import telemetry_bus
from ..timer_scheduler import timer_scheduler

HOST = "megaup.net"
CHECK_HOST = "download.megaup.net"
# The page counts down 6 seconds, but its server takes the link after about 2 (measured 2026-12-22).
# An early request restarts that clock, so a refusal is followed by the full wait.
SHORT_WAIT = 3
_MAX_PAGE = 2 * 1024 * 1024
_CONTROL = re.compile(r"""href=["'](https://download\.megaup\.net/\?url=[^"'<>\s]+)["']""", re.I)
_LINK = re.compile(r"""https://megaup\.net/([\da-f]{32})\?pt=[^"'<>\\\s]+""", re.I)
_WAIT = re.compile(r"countdownTime\s*=\s*(0x[\da-f]+|\d+)", re.I)
_UNITS = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}


def _file_id(url: str) -> str:
    return urllib.parse.urlsplit(url).path.strip("/").split("/")[0].lower()


def _handoff(url: str, reason: str) -> NeedsUser:
    return NeedsUser(f"MegaUp requires browser interaction ({reason})", "browser_handoff", {"url": url, "reason": reason})


def _identity(secrets: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    """The clearance cookies and the browser they were issued to; Cloudflare checks them together."""
    cookies = secrets.get("cookies")
    cookies = {str(k): str(v) for k, v in cookies.items()} if isinstance(cookies, dict) else {}
    agent = secrets.get("user_agent")
    if "cf_clearance" not in cookies:
        cached = http_client.clearance_cache.get_clearance(CHECK_HOST)
        if cached:
            cookies, agent = {**cookies, **cached.cookies}, cached.user_agent or agent
    return ({"User-Agent": str(agent)} if agent else {}), cookies


def _get(url: str, file_id: str, headers: dict[str, str], cookies: dict[str, str] | None = None, *, redirects: bool = True):
    # One cookie jar per file: MegaUp ties the pending download to the session that opened its page.
    return http_client.request("GET", url, headers=headers, cookies=cookies, timeout=20,
                               allow_redirects=redirects, session_key=f"megaup:{file_id}")


def _raise_for_status(status: int, step: str) -> None:
    if status in {429, 509}:
        raise ProviderMappedError(f"MegaUp {step} rate limited (HTTP {status})", "rate_limited", status)
    if status >= 500:
        raise ProviderMappedError(f"MegaUp {step} is unavailable (HTTP {status})", "transient_network", status)


def _file_page(url: str, headers: dict[str, str]) -> tuple[str, str, int | None]:
    """The page's text, the file's name and its rounded size."""
    page = _get(url, _file_id(url), headers)
    text = page.read(_MAX_PAGE).decode("utf-8", "replace")
    if page.status == 404 or (not _CONTROL.search(text) and re.search(r"File Not Found|no longer available", text)):
        raise ProviderMappedError("MegaUp: file not found or deleted", "not_found", 404)
    _raise_for_status(page.status, "file page")
    title = re.search(r"<title>\s*(.+?)\s*-\s*MegaUp\s*</title>", text, re.I | re.S)
    name = html.unescape(title[1]) if title else urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1])
    name = re.sub(r"[/\\]", "_", name)
    size = re.search(re.escape(html.escape(name, quote=False)) + r"\s*\(([\d.]+)\s*([KMGT]?B)\)", text)
    return text, name, int(float(size[1]) * _UNITS[size[2]]) if size else None


def enumerate(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    """Name and size from the file page alone, so listing a link never raises the check."""
    _text, name, size = _file_page(url, _identity(secrets or {})[0])
    return [ResolvedItem("megaup", url, name, name, size=size, metadata={"type": "file"}, item_id=_file_id(url))]


def resolve(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    secrets = secrets or {}
    file_id = _file_id(url)
    headers, cookies = _identity(secrets)
    text, name, _size = _file_page(url, headers)
    control = _CONTROL.search(text)
    if not control:
        raise _handoff(url, "download control unavailable")
    check_url = html.unescape(control[1])

    page = _get(check_url, file_id, {**headers, "Referer": url}, cookies)
    text = page.read(_MAX_PAGE).decode("utf-8", "replace")
    if page.status in {403, 503} and "just a moment" in text[:4096].lower():
        if secrets.get("captcha_solution"):
            raise _handoff(check_url, "the check was completed but MegaUp asked for it again")
        raise NeedsCaptcha("MegaUp requires a browser check", "browser_session",
                           {"url": check_url, "page_url": check_url, "host": CHECK_HOST})
    _raise_for_status(page.status, "download page")
    link = next((m[0] for m in _LINK.finditer(text) if m[1].lower() == file_id), None)
    if not link:
        raise _handoff(check_url, f"download link unavailable, HTTP {page.status}")

    wait = _WAIT.search(text)
    shown = int(wait[1], 0) if wait else 6
    direct = ""
    for seconds in (min(SHORT_WAIT, shown), shown):
        timer = {"task_id": secrets.get("task_id"), "page_shows": shown}
        timer_scheduler.arm(HOST, file_id, seconds, source="megaup_page", telemetry_ctx=timer)
        timer_scheduler.wait_for_sync(HOST, file_id, telemetry_ctx=timer)
        answer = _get(link, file_id, {**headers, "Referer": f"https://{CHECK_HOST}/"}, redirects=False)
        _raise_for_status(answer.status, "download link")
        direct = str(answer.headers.get("Location") or answer.headers.get("location") or "")
        target = urllib.parse.urlsplit(direct)
        if target.scheme == "https" and target.hostname and target.hostname.removeprefix("www.") != HOST:
            break
        telemetry_bus.record(level="INFO", subsystem="engine:resolve", tier="engine",
                             message=f"[MEGAUP_LINK_REFUSED] MegaUp returned to its file page after a {seconds}s wait",
                             context={"task_id": secrets.get("task_id"), "waited": seconds, "page_shows": shown})
    else:
        raise ProviderMappedError("MegaUp returned to its file page instead of the file", "transient_network", answer.status)

    with http_client.request("GET", direct, headers={**headers, "Range": "bytes=0-511"}, stream=True, timeout=20) as probe:
        _raise_for_status(probe.status, "file server")
        info = {str(k).lower(): str(v) for k, v in probe.headers.items()}
        prefix = probe.read(512)
        if probe.status not in {200, 206} or is_file_response(info) is None or not prefix or has_html_prefix(prefix):
            raise ProviderMappedError(f"MegaUp's file server sent a page instead of the file (HTTP {probe.status})",
                                      "transient_network", probe.status)
    total = info.get("content-range", "").rpartition("/")[2] if probe.status == 206 else info.get("content-length", "")
    return [ResolvedItem("megaup", url, name, name, size=int(total) if total.isdigit() else None, direct_url=direct,
                         headers=dict(headers), metadata={"type": "file"}, item_id=file_id)]

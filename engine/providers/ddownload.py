"""DDownload: one page holding a 30 second wait, a Turnstile check and the form that returns the file link.

Every file needs its own Turnstile answer. The engine solves it; this module keeps the form it belongs
to in the resumable operation, so the wait runs while the check is being solved.
"""
from __future__ import annotations

import html
import re
import time
import urllib.parse
from typing import Any

from .. import http_client
from ..errors import NeedsUser, ProviderMappedError
from ..models import ResolvedItem
from ..timer_scheduler import timer_scheduler
from .hosted import browser_headers, merged_cookies, parse_size, raise_for_host_status, response_cookies, wait_seconds
from .xfs_template import XFS_FORM_RE, parse_xfs_form, xfs_is_gone

HOST = "ddownload.com"
CONTINUATION_KEY = "_engine_continuation"
_MAX_PAGE = 2 * 1024 * 1024


def _code(url: str) -> str:
    return urllib.parse.urlsplit(url).path.strip("/").split("/")[0]


def _page_url(url: str) -> str:
    return f"https://{HOST}{urllib.parse.urlsplit(url).path}"


def _agent(secrets: dict[str, Any], url: str | None = None) -> dict[str, str]:
    return browser_headers(secrets, url=url or f"https://{HOST}/")


def _read(url: str, secrets: dict[str, Any]) -> tuple[str, dict[str, str]]:
    page = _page_url(url)
    response = http_client.request("GET", page, headers=_agent(secrets, page), timeout=20)
    text = response.read(_MAX_PAGE).decode("utf-8", "replace")
    raise_for_host_status("DDownload", response.status)
    if xfs_is_gone(text):
        raise ProviderMappedError("DDownload: file not found or deleted", "not_found", 404)
    return text, response_cookies(response)


def _name_and_size(text: str, url: str) -> tuple[str, int | None]:
    name = re.search(r"""class=["']dk-dl-name["'][^>]*title=["']([^"']+)""", text)
    size = re.search(r"""class=["']dk-dl-size["'][^>]*>\s*([^<]+)""", text)
    label = html.unescape(name[1]) if name else urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1])
    return re.sub(r"[/\\]", "_", label), parse_size(size[1]) if size else None


def _pending(text: str, url: str, cookies: dict[str, str]) -> dict[str, Any]:
    """The form to send once Turnstile is answered. Raises when the page offers no free download now."""
    form = parse_xfs_form(text)
    fields = form.fields if form else {}
    site_key = form.turnstile_site_key if form else None
    if not site_key or not fields.get("rand"):
        wait = wait_seconds(text)
        if wait:
            raise ProviderMappedError(f"DDownload's free quota is used up for about {round(wait / 60) or 1} more minutes",
                                      "quota", retry_after=wait)
        raise NeedsUser("Continue the DDownload download in your browser", "browser_handoff",
                        {"url": _page_url(url), "reason": "form_not_recognised"})
    now = time.time_ns()
    return {
        "provider": "ddownload", "source_url": url, "fields": fields, "cookies": cookies, "site_key": site_key,
        "name": _name_and_size(text, url)[0],
        "ready_unix_ns": now + (form.countdown_seconds if form and form.countdown_seconds is not None else 30) * 1_000_000_000,
        "expires_unix_ns": now + 5 * 60 * 1_000_000_000,
    }


def _check(url: str, state: dict[str, Any], **details: Any) -> NeedsUser:
    page = _page_url(url)
    return NeedsUser("DDownload requires Cloudflare Turnstile verification", "turnstile", {
        "url": page, "page_url": page, "host": HOST, "site_key": state["site_key"], CONTINUATION_KEY: state, **details})


def enumerate(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    text, _ = _read(url, dict(secrets or {}))
    name, size = _name_and_size(text, url)
    return [ResolvedItem("ddownload", url, name, name, size=size, metadata={"type": "file"}, item_id=_code(url))]


def resolve(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    secrets = dict(secrets or {})
    state = secrets.get("_provider_continuation")
    token = str(secrets.get("turnstile_token") or "")
    ours = isinstance(state, dict) and state.get("provider") == "ddownload" and state.get("source_url") == url
    if not (token and ours and int(state["expires_unix_ns"]) > time.time_ns()):
        text, cookies = _read(url, secrets)
        raise _check(url, _pending(text, url, cookies))

    # Sent early, the form is refused as "Skipped countdown" and the answer is spent.
    code, timer = _code(url), {"task_id": secrets.get("task_id")}
    left = (int(state["ready_unix_ns"]) - time.time_ns()) / 1_000_000_000 + 1
    if left > 0:
        timer_scheduler.arm(HOST, code, left, source="ddownload_page", telemetry_ctx=timer)
        timer_scheduler.wait_for_sync(HOST, code, telemetry_ctx=timer)
    page = _page_url(url)
    req_headers = {**_agent(secrets, page), "Referer": page}
    req_cookies = merged_cookies(state["cookies"], secrets)
    answer = http_client.request("POST", page, data={**state["fields"], "cf-turnstile-response": token},
                                 headers=req_headers, cookies=req_cookies,
                                 timeout=20, allow_redirects=False)
    direct = str(answer.headers.get("Location") or answer.headers.get("location") or "")
    target = urllib.parse.urlsplit(direct)
    if target.scheme in {"http", "https"} and target.hostname and target.hostname.removeprefix("www.") != HOST:
        return [ResolvedItem("ddownload", url, state["name"], state["name"], direct_url=direct,
                             headers=req_headers,
                             metadata={"type": "file", "max_segments": 1}, item_id=code)]
    text = answer.read(_MAX_PAGE).decode("utf-8", "replace")
    raise_for_host_status("DDownload", answer.status)
    reason = "skipped_countdown" if "Skipped countdown" in text else "answer_not_accepted"
    raise _check(url, _pending(text, url, state["cookies"]), response_status=answer.status, response_reason=reason)

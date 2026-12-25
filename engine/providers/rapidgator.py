"""Rapidgator's free download: a start request, a two minute wait, a Turnstile check, then the file link.

The site opens its check only after the whole wait and only in the session that waited, so the wait comes
first and the session's cookies go to whoever answers the check.
"""
from __future__ import annotations

import html
import json
import re
import time
import urllib.parse
from typing import Any

from .. import http_client
from ..errors import NeedsUser, ProviderMappedError, ProviderUnavailable
from ..models import ResolvedItem
from ..timer_scheduler import timer_scheduler
from .hosted import browser_headers, merged_cookies, parse_size, raise_for_host_status, response_cookies

HOST = "rapidgator.net"
CONTINUATION_KEY = "_engine_continuation"
_SITE = f"https://{HOST}"
_CHECK = f"{_SITE}/download/captcha"
_MAX_PAGE = 2 * 1024 * 1024
_LONGEST_WAIT = 180  # the plugin's call_seconds leaves room for this
_SITE_KEY = re.compile(r"""class=["']cf-turnstile["'][^>]*data-sitekey=["']([^"']+)""", re.I)
_FILE_ID = re.compile(r"var\s+fid\s*=\s*['\"]?(\d+)")
_WAIT = re.compile(r"var\s+secs\s*=\s*['\"]?(\d+)")
_LINK = re.compile(r"""return\s+["'](https?://[\w-]+\.rapidgator\.net/[^"'\s<>]+)["']""", re.I)
_PREMIUM = re.compile(r"(?:only|just) (?:for |by |to )?premium|premium (?:users? |accounts? )?only|for premium (?:users|members) only", re.I)
_TOO_BIG = re.compile(r"can download files up to ([\d.,]+\s*[KMGT]?B)", re.I)
_DELAY = re.compile(r"not less than\s+(\d+)\s*min", re.I)
_PAUSE = re.compile(r"1 file per (\d+) minutes", re.I)
_LIMIT = re.compile(r"reached your (daily|hourly) downloads? limit", re.I)


def _page_url(url: str) -> str:
    return f"{_SITE}{urllib.parse.urlsplit(url).path}"


def _words(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<script.*?</script>|<style.*?</style>|<[^>]+>", " ", text, flags=re.I | re.S))).strip()


class _Visit:
    """One free visitor's session. Its cookies outlive the plugin call."""

    def __init__(self, url: str, secrets: dict[str, Any], cookies: dict[str, str] | None = None):
        self.page = _page_url(url)
        self.cookies = merged_cookies(cookies, secrets)
        self.headers = browser_headers(secrets, url=self.page)

    def call(self, method: str, url: str, *, referer: str = "", ajax: bool = False, data: dict[str, str] | None = None,
             redirects: bool = True) -> tuple[str, Any]:
        headers = {**self.headers, **({"Referer": referer} if referer else {}), **({"X-Requested-With": "XMLHttpRequest"} if ajax else {})}
        answer = http_client.request(method, url, data=data, headers=headers, cookies=self.cookies, timeout=20, allow_redirects=redirects)
        text = answer.read(_MAX_PAGE).decode("utf-8", "replace")
        if answer.status == 404 or re.search(r"404 File not found", text, re.I):
            raise ProviderMappedError("Rapidgator: file not found or deleted", "not_found", 404)
        raise_for_host_status("Rapidgator", answer.status)
        self.cookies.update(response_cookies(answer))
        return text, answer

    def ask(self, path: str, **query: str) -> dict[str, Any]:
        text, _ = self.call("GET", f"{_SITE}{path}?{urllib.parse.urlencode(query)}", referer=self.page, ajax=True)
        try:
            answer = json.loads(text)
        except ValueError as exc:
            raise ProviderUnavailable("Rapidgator gave an answer that could not be read") from exc
        return answer if isinstance(answer, dict) else {}


def _describe(text: str, url: str) -> ResolvedItem:
    parts = urllib.parse.urlsplit(url).path.strip("/").split("/")
    title = re.search(r"<title>\s*Download file\s+(.+?)\s*</title>", text, re.I | re.S)
    name = html.unescape(title[1]) if title else urllib.parse.unquote(parts[-1]).removesuffix(".html")
    name = re.sub(r"[/\\]", "_", name)
    size = re.search(r"File size:\s*(?:<[^>]+>\s*)*([\d.,]+\s*[KMGT]?B)", text, re.I)
    return ResolvedItem("rapidgator", url, name, name, size=parse_size(size[1]) if size else None,
                        metadata={"type": "file"}, item_id=parts[1] if len(parts) > 1 else name)


def _known_refusal(said: str) -> ProviderMappedError | None:
    if big := _TOO_BIG.search(said):
        return ProviderMappedError(f"Rapidgator: premium required. Free downloads stop at {big[1]}", "provider_rejected")
    if _PREMIUM.search(said):
        return ProviderMappedError("Rapidgator: premium required. The file's owner turned off free downloads", "provider_rejected")
    limit = _LIMIT.search(said)
    if limit or _DELAY.search(said):
        # The site never says when the last file was, so this is the longest it can take.
        pause = _DELAY.search(said) or _PAUSE.search(said)
        minutes = 360 if limit and limit[1].lower() == "daily" else int(pause[1]) if pause else 120
        what = "daily free limit is reached" if minutes == 360 else f"free limit is one file every {minutes} minutes"
        return ProviderMappedError(f"Rapidgator's {what}. Trying again in {minutes} minutes, or pick another mirror",
                                   "quota", retry_after=minutes * 60)
    return None


def _handoff(url: str, reason: str, message: str = "") -> NeedsUser:
    return NeedsUser(message or "Continue the Rapidgator download in your browser", "browser_handoff",
                     {"url": _page_url(url), "reason": reason})


def _refusal(said: str, url: str) -> Exception:
    said = _words(said)
    # A whole page says nothing useful in a download's row.
    short = f"Rapidgator did not start the free download: {said}" if 0 < len(said) <= 240 else ""
    return _known_refusal(said) or _handoff(url, "site_refused", short)


def _check(url: str, visit: _Visit, name: str, text: str, **details: Any) -> Exception:
    key = _SITE_KEY.search(text)
    if not key:
        return _known_refusal(_words(text)) or _handoff(url, "check_not_recognised")
    state = {"provider": "rapidgator", "source_url": url, "cookies": visit.cookies, "name": name,
             "expires_unix_ns": time.time_ns() + 15 * 60 * 1_000_000_000}
    return NeedsUser("Rapidgator requires Cloudflare Turnstile verification", "turnstile", {
        "url": _CHECK, "page_url": _CHECK, "host": HOST, "site_key": key[1], "cookies": visit.cookies, CONTINUATION_KEY: state, **details})


def _open_check(url: str, secrets: dict[str, Any]) -> Exception:
    """Press Slow Download and wait, as the page does. The site then lets this session see its check."""
    visit = _Visit(url, secrets)
    text, _ = visit.call("GET", visit.page)
    # The page lets a visitor over the limit start the wait, and refuses them only after it.
    if refused := _known_refusal(_words(text)):
        raise refused
    file_id, shown = _FILE_ID.search(text), _WAIT.search(text)
    if not file_id or not shown:
        raise _handoff(url, "page_not_recognised")
    seconds = int(shown[1])
    if seconds > _LONGEST_WAIT:
        raise _handoff(url, "wait_too_long", f"Rapidgator asks for a {seconds} second wait. Continue in your browser")
    started = visit.ask("/download/AjaxStartTimer", fid=file_id[1])
    if started.get("state") != "started" or not started.get("sid"):
        raise _refusal(str(started.get("code") or ""), url)
    timer = {"task_id": secrets.get("task_id")}
    timer_scheduler.arm(HOST, file_id[1], seconds + 1, source="rapidgator_page", telemetry_ctx=timer)
    timer_scheduler.wait_for_sync(HOST, file_id[1], telemetry_ctx=timer)
    ready = visit.ask("/download/AjaxGetDownloadLink", sid=str(started["sid"]))
    if ready.get("state") != "done":
        raise _refusal(str(ready.get("code") or ""), url)
    check, _ = visit.call("GET", _CHECK, referer=visit.page)
    return _check(url, visit, _describe(text, url).display_name, check)


def enumerate(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    visit = _Visit(url, dict(secrets or {}))
    return [_describe(visit.call("GET", visit.page)[0], url)]


def resolve(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    secrets = dict(secrets or {})
    state, token = secrets.get("_provider_continuation"), str(secrets.get("turnstile_token") or "")
    ours = isinstance(state, dict) and state.get("provider") == "rapidgator" and state.get("source_url") == url
    if not (token and ours and int(state["expires_unix_ns"]) > time.time_ns()):
        raise _open_check(url, secrets)

    visit = _Visit(url, secrets, state["cookies"])
    text, answer = visit.call("POST", _CHECK, referer=_CHECK, redirects=False, data={
        "DownloadCaptchaForm[verifyCode]": token, "cf-turnstile-response": token})
    found = _LINK.search(text)
    direct = html.unescape(found[1]) if found else str(answer.headers.get("Location") or "")
    if (urllib.parse.urlsplit(direct).hostname or HOST).removeprefix("www.") == HOST:
        if _SITE_KEY.search(text):
            raise _check(url, visit, state["name"], text, response_status=answer.status, response_reason="answer_not_accepted")
        raise _refusal(text, url)
    return [ResolvedItem("rapidgator", url, state["name"], state["name"], direct_url=direct,
                         headers={"User-Agent": visit.headers["User-Agent"], "Referer": _CHECK},
                         # Its file server answers a Range header with 400 "Unexpected range request", and a link works once.
                         metadata={"type": "file", "max_segments": 1, "whole_file_only": True}, item_id=_describe("", url).item_id)]

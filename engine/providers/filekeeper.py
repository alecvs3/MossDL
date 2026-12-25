"""FileKeeper: a short wait on the file's page, then a form whose answer is the file's own link.

The site keeps the chosen file in a cookie, so every call carries its own cookies and never another file's.
"""
from __future__ import annotations

import html
import re
import urllib.parse
from typing import Any

from .. import http_client
from ..errors import NeedsUser, ProviderMappedError
from ..models import ResolvedItem
from ..timer_scheduler import timer_scheduler
from .hosted import BROWSER_USER_AGENT, parse_size, raise_for_host_status, response_cookies, wait_seconds

HOST = "filekeeper.net"
_SITE = f"https://{HOST}"
_FORM_PAGE = f"{_SITE}/download"
_MAX_PAGE = 2 * 1024 * 1024
_LONGEST_WAIT = 90  # the plugin's call_seconds leaves room for this
_DETAILS = re.compile(r"""<div\b[^>]*\bid=["']download-countdown["'][^>]*>""", re.I)
_ATTRIBUTE = re.compile(r"""\bdata-([\w-]+)=["']([^"']*)["']""", re.I)
_TILE = r"""<p\b[^>]*>\s*%s\s*</p>\s*<p\b[^>]*>\s*([^<]+?)\s*</p>"""
_PREMIUM = re.compile(r"(?:only|just) (?:for |by |to )?premium|premium (?:users? |accounts? |members? )?only|for premium (?:users|members) only", re.I)


def _code(url: str) -> str:
    return urllib.parse.urlsplit(url).path.strip("/").split("/")[0]


def _words(text: str) -> str:
    text = re.sub(r"<script.*?</script>|<style.*?</style>|<!--.*?-->|<[^>]+>", " ", text, flags=re.I | re.S)
    return " ".join(html.unescape(text).split())


def _call(method: str, url: str, secrets: dict[str, Any], cookies: dict[str, str], **options: Any) -> tuple[str, str]:
    """(page, where it redirects to). Redirects are not followed, so each answer's cookies are kept."""
    headers = {"User-Agent": str(secrets.get("user_agent") or BROWSER_USER_AGENT), "Accept-Language": "en", **options.pop("headers", {})}
    answer = http_client.request(method, url, headers=headers, cookies=cookies, timeout=20, allow_redirects=False, **options)
    text = answer.read(_MAX_PAGE).decode("utf-8", "replace")
    raise_for_host_status("FileKeeper", answer.status)
    cookies.update(response_cookies(answer))
    moved = str(answer.headers.get("Location") or answer.headers.get("location") or "")
    return text, urllib.parse.urljoin(url, moved) if moved else ""


def _is_file_link(link: str) -> bool:
    parts = urllib.parse.urlsplit(link)
    return parts.scheme in {"http", "https"} and bool(parts.hostname) and parts.hostname.removeprefix("www.") != HOST


def _open(url: str, secrets: dict[str, Any]) -> tuple[str, dict[str, str]]:
    """The file's page and the session it belongs to."""
    cookies: dict[str, str] = {}
    text, moved = _call("GET", f"{_SITE}{urllib.parse.urlsplit(url).path}", secrets, cookies)
    if moved == _FORM_PAGE:
        text, moved = _call("GET", moved, secrets, cookies)
    if moved:
        raise _handoff(url, "unexpected_redirect")
    return text, cookies


def _describe(text: str, url: str) -> ResolvedItem:
    name, size = (re.search(_TILE % label, text, re.I) for label in ("File name", "File size"))
    label = html.unescape(name[1]) if name else urllib.parse.unquote(urllib.parse.urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1])
    label = re.sub(r"[/\\]", "_", label)
    return ResolvedItem("filekeeper", url, label, label, size=parse_size(size[1]) if size else None,
                        metadata={"type": "file"}, item_id=_code(url))


def _handoff(url: str, reason: str) -> NeedsUser:
    return NeedsUser("Continue the FileKeeper download in your browser", "browser_handoff", {"url": url, "reason": reason})


def _refusal(text: str, url: str) -> Exception:
    said = _words(text)
    if wait := wait_seconds(said):
        return ProviderMappedError(f"FileKeeper's free limit is reached for about {round(wait / 60) or 1} more minutes",
                                   "quota", retry_after=wait)
    if _PREMIUM.search(said):
        return ProviderMappedError("FileKeeper: premium required. The file's owner turned off free downloads", "provider_rejected")
    return _handoff(url, "page_not_recognised")


def enumerate(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    return [_describe(_open(url, dict(secrets or {}))[0], url)]


def resolve(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    secrets = dict(secrets or {})
    text, cookies = _open(url, secrets)
    item, shown = _describe(text, url), _DETAILS.search(text)
    details = {key.lower(): html.unescape(value) for key, value in _ATTRIBUTE.findall(shown[0])} if shown else {}
    if not details.get("code") or not details.get("countdown", "").isdigit():
        raise _refusal(text, url)
    if details.get("has-captcha") == "true":
        raise _handoff(url, "check_not_recognised")  # the page has always said "false"; what it would show is unknown
    password = str(secrets.get("password") or "")
    if details.get("has-password") == "true" and not password:
        raise NeedsUser("FileKeeper link requires a password", "password")
    seconds = int(details["countdown"])
    if seconds > _LONGEST_WAIT:
        raise _handoff(url, "wait_too_long")
    if seconds:
        timer = {"task_id": secrets.get("task_id")}
        timer_scheduler.arm(HOST, details["code"], seconds + 1, source="filekeeper_page", telemetry_ctx=timer)
        timer_scheduler.wait_for_sync(HOST, details["code"], telemetry_ctx=timer)

    text, link = _call("POST", _FORM_PAGE, secrets, cookies, headers={"Origin": _SITE, "Referer": _FORM_PAGE}, data={
        "op": "download2", "id": details["code"], "rand": details.get("rand", ""), "referer": details.get("referer", ""),
        "method_free": details.get("method") or "Free download", "down_direct": "1", **({"password": password} if password else {})})
    if not _is_file_link(link):
        if password and _DETAILS.search(text):
            raise NeedsUser("FileKeeper did not accept the password", "password")
        raise _refusal(text, url)
    # The page rounds the size, so the transfer learns the real one from the file server.
    item.size, item.direct_url = None, link
    item.headers = {"User-Agent": str(secrets.get("user_agent") or BROWSER_USER_AGENT), "Referer": f"{_SITE}/"}
    return [item]

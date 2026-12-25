"""AkiraBox's free download: the file's page, a Turnstile check, then a link the page asks for itself.

The page sends the check's answer the moment it passes, so an answer read from the page is already spent.
What counts is the link the page received; the browser solver hands it over as `direct_url`.
"""
from __future__ import annotations

import json
import re
import urllib.parse
from typing import Any

from .. import http_client
from ..errors import NeedsUser, ProviderMappedError, ProviderUnavailable
from ..models import ResolvedItem
from ..timer_scheduler import timer_scheduler
from .hosted import BROWSER_USER_AGENT, raise_for_host_status, wait_seconds

HOST = "akirabox.to"
_SITE = f"https://{HOST}"
_MAX_PAGE = 2 * 1024 * 1024
_LONGEST_WAIT = 180
_FILE_ID = re.compile(r"^/([A-Za-z0-9]{4,40})/file(?:/|$)")
_PUSHED = re.compile(r'self\.__next_f\.push\(\[1,"((?:[^"\\]|\\.)*)"\]\)')
_LIMIT = re.compile(r"\b(?:limit|quota|too many|try again (?:in|later)|come back)\b", re.I)
_PREMIUM = re.compile(r"\bpremium\b", re.I)


def _file_id(url: str) -> str:
    found = _FILE_ID.match(urllib.parse.urlsplit(url).path)
    if not found:
        raise ProviderUnavailable("This is not the link of an AkiraBox file")
    return found[1]


def _headers(secrets: dict[str, Any]) -> dict[str, str]:
    return {"User-Agent": str(secrets.get("user_agent") or BROWSER_USER_AGENT), "Accept-Language": "en"}


def _handoff(page: str, reason: str, message: str) -> NeedsUser:
    return NeedsUser(message, "browser_handoff", {"url": page, "reason": reason})


def _page_data(text: str) -> dict[str, Any] | None:
    """What the page was drawn from: `file` (name, size, password) and `limits` (wait, check)."""
    data = "".join(json.loads(f'"{part}"') for part in _PUSHED.findall(text))
    for start in re.finditer(r'\{"file":\{"id":', data):
        try:
            found, _ = json.JSONDecoder().raw_decode(data, start.start())
        except ValueError:
            continue
        return found
    return None


def _describe(url: str, secrets: dict[str, Any]) -> tuple[ResolvedItem, dict[str, Any]]:
    file_id = _file_id(url)
    page = f"{_SITE}/{file_id}/file"
    answer = http_client.request("GET", page, headers=_headers(secrets), timeout=20)
    if answer.status == 404:
        raise ProviderMappedError("AkiraBox: file not found or deleted", "not_found", 404)
    raise_for_host_status("AkiraBox", answer.status)
    shown = _page_data(answer.read(_MAX_PAGE).decode("utf-8", "replace"))
    if not shown:
        raise _handoff(page, "page_not_recognised", "AkiraBox changed its page. Continue in your browser")
    file = shown["file"]
    name, extension = str(file.get("name") or file_id), str(file.get("extension") or "")
    if extension and not name.lower().endswith(f".{extension.lower()}"):
        name = f"{name}.{extension}"
    name = re.sub(r"[/\\]", "_", name)
    size = file.get("size")
    item = ResolvedItem("akirabox", url, name, name, size=size if isinstance(size, int) and size > 0 else None,
                        metadata={"type": "file"}, item_id=file_id)
    return item, shown


def _refusal(said: str, status: int, retry_after: str, page: str) -> Exception:
    if status == 404:
        return ProviderMappedError("AkiraBox: file not found or deleted", "not_found", 404)
    if status == 429 or _LIMIT.search(said):
        seconds = int(retry_after) if retry_after.isdigit() else wait_seconds(re.sub(r"\btry again in\b", "wait", said, flags=re.I))
        return ProviderMappedError(f"AkiraBox: {said or 'the free limit is reached'}", "quota",
                                   retry_after=int(seconds) if seconds else None)
    if _PREMIUM.search(said):
        return ProviderMappedError(f"AkiraBox: premium required. {said}", "provider_rejected")
    if status >= 500:
        return ProviderMappedError(f"AkiraBox is unavailable (HTTP {status})", "transient_network", status)
    return _handoff(page, "site_refused", f"AkiraBox did not start the download: {said or f'HTTP {status}'}")


def _check(page: str, **details: Any) -> NeedsUser:
    return NeedsUser("AkiraBox requires Cloudflare Turnstile verification", "turnstile",
                     {"url": page, "page_url": page, "host": HOST, **details})


def _ask_for_link(file_id: str, page: str, token: str, secrets: dict[str, Any]) -> str:
    answer = http_client.request(
        "POST", f"{_SITE}/api/files/{file_id}/download", json_data={"captcha": token} if token else {},
        headers={**_headers(secrets), "Referer": page, "Origin": _SITE}, timeout=20)
    try:
        said = json.loads(answer.read(_MAX_PAGE))
    except ValueError:
        said = {}
    said = said if isinstance(said, dict) else {}
    if said.get("ok") and _is_link(said.get("url")):
        return str(said["url"])
    message = " ".join(str(said.get("error") or "").split())[:240]
    if said.get("captcha"):
        raise _check(page, **({"response_status": answer.status, "response_reason": "answer_not_accepted"} if token else {}))
    raise _refusal(message, answer.status, str(answer.headers.get("Retry-After") or ""), page)


def _is_link(url: Any) -> bool:
    parts = urllib.parse.urlsplit(str(url or ""))
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and bool(re.search(r"(?:^|\.)akirabox\.(?:com|to|xyz)$", host)) and not _FILE_ID.match(parts.path)


def enumerate(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    return [_describe(url, dict(secrets or {}))[0]]


def resolve(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    secrets = dict(secrets or {})
    item, shown = _describe(url, secrets)
    file_id = str(item.item_id)
    page = f"{_SITE}/{file_id}/file"
    if shown["file"].get("password"):
        raise _handoff(page, "password", "This AkiraBox file has a password. Open it in your browser")
    limits = shown.get("limits") or {}
    if _is_link(secrets.get("direct_url")):
        direct = str(secrets["direct_url"])
    else:
        token = str(secrets.get("turnstile_token") or "")
        if limits.get("captcha", True) and not token:
            raise _check(page)  # the browser sits through the page's own wait
        seconds = int(limits.get("waitSeconds") or 0)
        if seconds > _LONGEST_WAIT:
            raise _handoff(page, "wait_too_long", f"AkiraBox asks for a {seconds} second wait. Continue in your browser")
        if seconds > 0:
            timer = {"task_id": secrets.get("task_id")}
            timer_scheduler.arm(HOST, file_id, seconds, source="akirabox_page", telemetry_ctx=timer)
            timer_scheduler.wait_for_sync(HOST, file_id, telemetry_ctx=timer)
        direct = _ask_for_link(file_id, page, token, secrets)
    item.direct_url = direct
    item.headers = {"User-Agent": _headers(secrets)["User-Agent"], "Referer": f"{_SITE}/"}
    return [item]

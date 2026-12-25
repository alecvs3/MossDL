"""NitroFlare: its public file API, then the free page's ticket, wait and hCaptcha.

The site makes the visitor wait first and check second. A plugin call may take two minutes and an
hCaptcha answer lives about as long, so most of the wait runs before the check and the rest after it.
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
from ..telemetry import telemetry_bus
from ..timer_scheduler import timer_scheduler
from .hosted import BROWSER_USER_AGENT, raise_for_host_status, response_cookies, wait_seconds

HOST = "nitroflare.com"
CONTINUATION_KEY = "_engine_continuation"
_API = f"https://{HOST}/api/v2/getFileInfo?files="
_AJAX = f"https://{HOST}/ajax/freeDownload.php"
_MAX_PAGE = 2 * 1024 * 1024
# Seconds left for after the check, and the longest wait one plugin call can hold.
_AFTER_CHECK, _LONGEST_WAIT = 45, 100
_SITE_KEY = re.compile(r"""class=["']h-captcha["'][^>]*data-sitekey=["']([^"']+)""", re.I)
_WAIT = re.compile(r"timerSeconds\s*=\s*(\d+)")
_BUTTON = re.compile(r"""<a\b[^>]*\bid=["']download["'][^>]*>""", re.I)
_LINK = re.compile(r"""href=["']([^"']+)""", re.I)


def _file_id(url: str) -> str:
    parts = urllib.parse.urlsplit(url).path.strip("/").split("/")
    if len(parts) < 2:
        raise ProviderMappedError("NitroFlare: this link names no file", "not_found", 404)
    return parts[1]


def _page_url(url: str) -> str:
    return f"https://{HOST}{urllib.parse.urlsplit(url).path}"


def _call(method: str, url: str, secrets: dict[str, Any], *, cookies: dict[str, str] | None = None, referer: str = "",
          data: dict[str, str] | None = None) -> tuple[str, Any]:
    headers = {"User-Agent": str(secrets.get("user_agent") or BROWSER_USER_AGENT), "Accept-Language": "en"}
    if referer:
        headers["Referer"] = referer
    if url == _AJAX:
        headers["X-Requested-With"] = "XMLHttpRequest"
    response = http_client.request(method, url, data=data, headers=headers, cookies=cookies, timeout=20)
    raise_for_host_status("NitroFlare", response.status)
    return response.read(_MAX_PAGE).decode("utf-8", "replace"), response


def _file_info(url: str, secrets: dict[str, Any]) -> dict[str, Any]:
    """Name, exact size and whether free downloads are allowed. A deleted file is absent from the answer."""
    file_id = _file_id(url)
    text, _ = _call("GET", _API + urllib.parse.quote(file_id), secrets)
    try:
        files = json.loads(text)["result"]["files"]
    except (ValueError, KeyError, TypeError) as exc:
        raise ProviderUnavailable("NitroFlare's file API gave an answer that could not be read") from exc
    info = files.get(file_id) if isinstance(files, dict) else None
    if not isinstance(info, dict) or info.get("status") != "online":
        raise ProviderMappedError("NitroFlare: file not found or deleted", "not_found", 404)
    return info


def _name(info: dict[str, Any], url: str) -> str:
    return re.sub(r"[/\\]", "_", html.unescape(str(info.get("name") or "")) or _file_id(url))


def _handoff(url: str, reason: str, message: str = "") -> NeedsUser:
    return NeedsUser(message or "Continue the NitroFlare download in your browser", "browser_handoff",
                     {"url": _page_url(url), "reason": reason})


def _refusal(text: str, url: str) -> Exception:
    """The site's plain-text answer when it gives no ticket or no link."""
    said = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text))).strip()[:240]
    if re.search(r"premium only", said, re.I):
        return ProviderMappedError("NitroFlare: premium required. The file's owner turned off free downloads", "provider_rejected")
    wait = wait_seconds(said)
    if wait:
        return ProviderMappedError(f"NitroFlare's free quota is used up for about {round(wait / 60) or 1} more minutes",
                                   "quota", retry_after=wait)
    if re.search(r"\bvpn\b|\bproxy\b", said, re.I):
        return ProviderMappedError(f"NitroFlare refuses free downloads on this connection: {said}", "provider_rejected")
    return _handoff(url, "site_refused", f"NitroFlare did not start the free download: {said}" if said else "")


def _wait_until(ready_ns: int, file_id: str, secrets: dict[str, Any], keep: float = 0) -> None:
    left = (ready_ns - time.time_ns()) / 1_000_000_000 - keep
    if left > 0:
        timer = {"task_id": secrets.get("task_id")}
        timer_scheduler.arm(HOST, file_id, min(left, _LONGEST_WAIT), source="nitroflare_page", telemetry_ctx=timer)
        timer_scheduler.wait_for_sync(HOST, file_id, telemetry_ctx=timer)


def _open_ticket(url: str, name: str, secrets: dict[str, Any]) -> dict[str, Any]:
    """Press Slow Download and Free Download as the page does; its clock starts with the second."""
    page = _page_url(url)
    _, first = _call("GET", page, secrets)
    cookies = response_cookies(first)
    text, second = _call("POST", page, secrets, cookies=cookies, referer=page, data={"goToFreePage": ""})
    cookies.update(response_cookies(second))
    key, shown = _SITE_KEY.search(text), _WAIT.search(text)
    if not key or not shown:
        raise _handoff(url, "free_page_not_recognised")
    seconds = int(shown[1])
    if seconds > _AFTER_CHECK + _LONGEST_WAIT:
        raise _handoff(url, "wait_too_long", f"NitroFlare asks for a {seconds} second wait. Continue in your browser")
    answer, _ = _call("POST", _AJAX, secrets, cookies=cookies, referer=page + "/free",
                      data={"method": "startTimer", "fileId": _file_id(url)})
    if answer.strip() != "1":
        raise _refusal(answer, url)
    now = time.time_ns()
    return {"provider": "nitroflare", "source_url": url, "cookies": cookies, "site_key": key[1], "name": name,
            "ready_unix_ns": now + (seconds + 1) * 1_000_000_000, "expires_unix_ns": now + 15 * 60 * 1_000_000_000}


def _check(url: str, state: dict[str, Any], **details: Any) -> NeedsUser:
    page = _page_url(url)
    return NeedsUser("NitroFlare requires hCaptcha verification", "hcaptcha", {
        "url": page, "page_url": page, "host": HOST, "site_key": state["site_key"], CONTINUATION_KEY: state, **details})


def _direct_link(text: str) -> str:
    button = _BUTTON.search(text)
    link = _LINK.search(button[0]) if button else None
    direct = html.unescape(link[1]) if link else ""
    target = urllib.parse.urlsplit(direct)
    ours = (target.hostname or "").removeprefix("www.") == HOST
    return direct if target.scheme in {"http", "https"} and target.hostname and not ours else ""


def enumerate(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    info = _file_info(url, dict(secrets or {}))
    name, size = _name(info, url), str(info.get("size") or "")
    return [ResolvedItem("nitroflare", url, name, name, size=int(size) if size.isdigit() else None,
                         metadata={"type": "file", "premium_only": bool(info.get("premiumOnly"))}, item_id=_file_id(url))]


def resolve(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    secrets = dict(secrets or {})
    file_id = _file_id(url)
    state = secrets.get("_provider_continuation")
    token = str(secrets.get("turnstile_token") or "")  # the engine's name for any check's answer
    ours = isinstance(state, dict) and state.get("provider") == "nitroflare" and state.get("source_url") == url
    if not (token and ours and int(state["expires_unix_ns"]) > time.time_ns()):
        if token:
            telemetry_bus.record(level="INFO", subsystem="engine:resolve", tier="engine",
                                 message="[NITROFLARE_TICKET_GONE] The answer's ticket is missing or expired; opening a new one",
                                 context={"task_id": secrets.get("task_id"), "had_ticket": ours})
        info = _file_info(url, secrets)
        if info.get("premiumOnly"):
            raise _refusal("premium only", url)
        state = _open_ticket(url, _name(info, url), secrets)
        _wait_until(int(state["ready_unix_ns"]), file_id, secrets, keep=_AFTER_CHECK)
        raise _check(url, state)

    _wait_until(int(state["ready_unix_ns"]), file_id, secrets)
    page = _page_url(url)
    text, _ = _call("POST", _AJAX, secrets, cookies=state["cookies"], referer=page + "/free",
                    data={"method": "fetchDownload", "h-captcha-response": token, "g-recaptcha-response": token})
    if text.startswith("0") and "captcha" in text.lower():
        raise _check(url, state, response_status=200, response_reason="answer_not_accepted")
    direct = _direct_link(text)
    if not direct:
        raise _refusal(text.removeprefix("0"), url)
    # The link works once, so it is not tried here; the transfer refuses a page sent in place of the file.
    return [ResolvedItem("nitroflare", url, state["name"], state["name"], direct_url=direct,
                         headers={"User-Agent": str(secrets.get("user_agent") or BROWSER_USER_AGENT), "Referer": page},
                         metadata={"type": "file", "max_segments": 1}, item_id=file_id)]

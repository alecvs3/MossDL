"""Outgoing-link scripts: "index.php?do=go&url=...", "away.php?to=...", "leech_out.php?a:...".

A site sends visitors to other sites through such a script. When it carries the address openly (plain,
URL-encoded or base64) the script need not be opened. When it does not, its redirect is asked for once.
"""
from __future__ import annotations

import base64
import re
import urllib.parse

from . import http_client
from .shortlink_resolver import is_safe_external_url
from .telemetry import telemetry_bus

_WORDS = {"go", "goto", "out", "outgoing", "away", "leave", "exit", "redirect", "redir", "external", "jump", "link", "leech_out"}
_ADDRESS_KEYS = ("url", "u", "to", "link", "href", "target", "dest", "destination", "goto", "site", "encryptedurl")
_KEYLESS = re.compile(r"(?:[a-z]{1,2}:)?(https?(?::|%3a).+|aHR0c[\w+/%=-]+)", re.I)
_COMPLETE = re.compile(r"https?://[^\s\"'<>\\]+", re.I)


def is_outgoing_script(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.query:
        return False
    name = parts.path.rstrip("/").rsplit("/", 1)[-1].lower().removesuffix(".php")
    action = urllib.parse.parse_qs(parts.query).get("do", [""])[0].lower()
    return name in _WORDS or (name in {"", "index"} and action in _WORDS)


def _read(value: str) -> str | None:
    """A complete address written plainly, URL-encoded once more, or as base64."""
    value = value.strip()
    for candidate in (value, urllib.parse.unquote(value)):
        if _COMPLETE.fullmatch(candidate):
            return candidate
    compact = urllib.parse.unquote(value).replace(" ", "+").translate(str.maketrans("-_", "+/")).rstrip("=")
    try:
        decoded = base64.b64decode(compact + "=" * (-len(compact) % 4), validate=True).decode().strip()
    except ValueError:  # not base64, not ASCII, or not text inside
        return None
    return decoded if _COMPLETE.fullmatch(decoded) else None


def _site(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")


def outgoing_target(url: str) -> str | None:
    """The other site's address an outgoing-link script carries openly, else None."""
    if not is_outgoing_script(url):
        return None
    query = urllib.parse.urlsplit(url).query
    params = urllib.parse.parse_qs(query)
    values = [params[key][0] for key in _ADDRESS_KEYS if key in params]
    # An address pasted in without encoding owns the rest of the query once it has a "?" of its own.
    unencoded = re.search(rf"(?:^|&)(?:{'|'.join(_ADDRESS_KEYS)})=(https?://[^&]*\?.*)$", query, re.I)
    if unencoded:
        values.insert(0, unencoded[1])
    elif keyless := _KEYLESS.fullmatch(query):
        values.append(keyless[1])
    for value in values:
        target = _read(value)
        if target and _site(target) != _site(url) and is_safe_external_url(target):
            return target
    _log("[OUTGOING_LINK_NOT_READABLE]", url, parameters=sorted(params))
    return None


def redirect_target(url: str, headers: dict[str, str]) -> str | None:
    """Where the script redirects to, asked once and without loading any page. None when it does not redirect."""
    try:
        response = http_client.request("GET", url, headers=headers, timeout=12, allow_redirects=False, stream=True)
        status, location = response.status, response.headers.get("Location") or response.headers.get("location") or ""
        response.close()
    except Exception as exc:  # the ordinary crawl still gets its turn and reports the failure
        _log("[OUTGOING_LINK_REDIRECT_FAILED]", url, error=type(exc).__name__)
        return None
    target = urllib.parse.urljoin(url, location) if location and 300 <= status < 400 else ""
    if not target or not is_safe_external_url(target):
        _log("[OUTGOING_LINK_NO_REDIRECT]", url, status=status, has_location=bool(location))
        return None
    return target


def led_back(requested: str, final: str, source: str) -> str | None:
    """Why a followed link got nowhere: it ended on the site's home page or on the page it was found on."""
    asked, ended, came_from = _page(requested), _page(final), _page(source)
    if not source or ended == asked:
        return None
    if ended == came_from:
        return "This link led back to the page it was on."
    if ended[1:] == ("", "") and ended[0] == asked[0]:
        return "This link led back to the site's home page."
    return None


def _page(url: str) -> tuple[str, str, str]:
    parts = urllib.parse.urlsplit(url)
    path = re.sub(r"/(?:index\.(?:php|html?))?$", "", parts.path)
    return _site(url), path, parts.query


def _log(message: str, url: str, **context: object) -> None:
    telemetry_bus.record(level="INFO", subsystem="engine:explore", tier="engine", message=message,
                         context={"host": _site(url), **context})

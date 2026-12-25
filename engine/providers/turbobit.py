"""Turbobit / trbt.cc / Hitfile resolver.

Handles canonical URL normalization (`trbt.cc`, `tbit.to`, `turbobit.net`),
metadata extraction, deleted/not-found detection, free-quota wait parsing,
and clean routing to Turbobit's free download page when interactive CAPTCHA
or countdown verification is required.
"""
from __future__ import annotations

import html
import re
import urllib.parse
from typing import Any

from .. import http_client
from ..errors import NeedsUser, ProviderMappedError
from ..models import ResolvedItem
from .hosted import browser_headers, merged_cookies, parse_size, raise_for_host_status, wait_seconds

HOSTS = ("turbobit.net", "trbt.cc", "tbit.to", "hitfile.net", "hil.to")
_MAX_PAGE = 2 * 1024 * 1024
_FILE_ID_RE = re.compile(r"/(?:download/free/)?([0-9a-z]{12})(?:/|\.|_|$)", re.I)
_TITLE_RE = re.compile(r"""class=["']file-title["'][^>]*>\s*([^<]+?)\s*<""", re.I)
_SIZE_RE = re.compile(r"""class=["']file-size["'][^>]*>\s*([^<]+?)\s*<""", re.I)
_OG_TITLE_RE = re.compile(r"""<title>\s*Download file\s+([^<]+?)\s*(?:\(|<|\|)""", re.I)
_GONE_RE = re.compile(
    r"File was not found|File not found|This document was not found|deleted by its owner|error-404",
    re.I,
)
_LIMIT_RE = re.compile(r"(?:limit reached|from your IP range the limit of connections|please wait)", re.I)
_TURNSTILE_RE = re.compile(r"""class=["'][^"']*cf-turnstile[^"']*["'][^>]*data-sitekey=["']([^"']+)""", re.I)


def _canonical_host(url: str) -> str:
    host = (urllib.parse.urlsplit(url).hostname or "turbobit.net").lower().removeprefix("www.")
    if host in {"trbt.cc", "tbit.to"}:
        return "turbobit.net"
    if host == "hil.to":
        return "hitfile.net"
    return host


def _file_id(url: str) -> str:
    m = _FILE_ID_RE.search(urllib.parse.urlsplit(url).path)
    return m.group(1) if m else urllib.parse.urlsplit(url).path.strip("/").split("/")[0].split(".")[0]


def _page_url(url: str) -> str:
    host = _canonical_host(url)
    fid = _file_id(url)
    return f"https://{host}/{fid}.html" if fid else url


def _free_page_url(url: str) -> str:
    host = _canonical_host(url)
    fid = _file_id(url)
    return f"https://{host}/download/free/{fid}" if fid else _page_url(url)


def _name_and_size(text: str, url: str) -> tuple[str, int | None]:
    tm = _TITLE_RE.search(text) or _OG_TITLE_RE.search(text)
    sm = _SIZE_RE.search(text)
    raw_name = html.unescape(tm.group(1).strip()) if tm else urllib.parse.unquote(
        urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1]
    )
    if raw_name.endswith(".html"):
        raw_name = raw_name[:-5]
    return re.sub(r"[/\\]", "_", raw_name or _file_id(url) or "turbobit_file"), parse_size(sm.group(1)) if sm else None


def _read(url: str, secrets: dict[str, Any]) -> tuple[str, str]:
    page = _page_url(url)
    resp = http_client.request(
        "GET",
        page,
        headers=browser_headers(secrets, url=page),
        cookies=merged_cookies(None, secrets),
        timeout=20,
        allow_redirects=True,
    )
    text = resp.read(_MAX_PAGE).decode("utf-8", "replace")
    raise_for_host_status("Turbobit", resp.status)
    if _GONE_RE.search(text):
        raise ProviderMappedError("Turbobit: file not found or deleted", "not_found", 404)
    return text, str(getattr(resp, "url", "") or page)


def enumerate(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    text, _ = _read(url, dict(secrets or {}))
    name, size = _name_and_size(text, url)
    return [ResolvedItem("turbobit", url, name, name, size=size, metadata={"type": "file"}, item_id=_file_id(url))]


def resolve(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    sec = dict(secrets or {})
    text, final_url = _read(url, sec)
    wait = wait_seconds(text)
    if wait and _LIMIT_RE.search(text):
        raise ProviderMappedError(
            f"Turbobit's free quota is used up for about {round(wait / 60) or 1} more minutes",
            "quota",
            retry_after=wait,
        )
    free_url = _free_page_url(final_url or url)
    sk = _TURNSTILE_RE.search(text)
    if sk:
        raise NeedsUser(
            "Turbobit requires Cloudflare Turnstile verification",
            "turnstile",
            {"url": free_url, "page_url": free_url, "host": _canonical_host(url), "site_key": sk.group(1)},
        )
    raise NeedsUser(
        "Continue the Turbobit free download in your browser (timer / CAPTCHA required)",
        "browser_handoff",
        {"url": free_url, "page_url": free_url, "host": _canonical_host(url), "reason": "turbobit_free_captcha", "can_show_page": True},
    )

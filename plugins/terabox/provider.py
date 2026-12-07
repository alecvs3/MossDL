"""Self-contained TeraBox public share enumerator and resolver."""

from __future__ import annotations

import json
import re
import urllib.parse
from typing import Any

from engine import http_client
from engine.errors import NeedsUser, ProviderMappedError, ProviderUnavailable
from engine.models import ResolvedItem

SUPPORTED_HOSTS = frozenset({
    "terabox.com", "1024tera.com", "1024terabox.com", "teraboxapp.com", "teraboxlink.com",
    "nephobox.com", "4funbox.com", "mirrobox.com", "momerybox.com", "freeterabox.com",
})
_API_ORIGIN = "https://www.1024terabox.com"
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
_JS_TOKEN_PATS = (
    re.compile(r"fn%28%22([A-Fa-f0-9]+)%22%29"),
    re.compile(r'fn\(["\']([A-Fa-f0-9]+)["\']\)'),
    re.compile(r'"jsToken"\s*:\s*"([^"]+)"'),
)
_COOKIE_ATTRS = frozenset({
    "path", "domain", "expires", "max-age", "samesite", "secure",
    "httponly", "priority", "partitioned", "version", "comment",
})
_NOT_FOUND_ERRNOS = frozenset({-7, -9, 105, 115, 145, 31066, 31079})
_PASSWORD_ERRNOS = frozenset({-12, -62, 118})
_AUTH_ERRNOS = frozenset({-1, -6, 140, 9013, 400141, 460030})
_RATE_LIMIT_ERRNOS = frozenset({31034, 31326})
_SESSION_MSG = "Share your TeraBox browser session via MossDL Capture or supply a valid `ndus` cookie."
_PAGE_SIZE, _MAX_PAGES, _MAX_DEPTH = 100, 20, 16


def parse_surl(url: str) -> tuple[str, str]:
    """Return ``(normalized_host, surl)`` from any TeraBox mirror share URL."""
    parsed = urllib.parse.urlsplit(str(url or "").strip())
    host = parsed.netloc.split("@")[-1].split(":")[0].lower().strip(".")
    host = host[4:] if host.startswith("www.") else host
    if host not in SUPPORTED_HOSTS:
        raise ProviderUnavailable(f"Unsupported TeraBox host: {host or 'empty'}")

    query = urllib.parse.parse_qs(parsed.query)
    raw = (query.get("surl") or query.get("shorturl") or [""])[0].strip()
    if not raw:
        parts = [p for p in parsed.path.split("/") if p]
        if "s" in parts and parts.index("s") + 1 < len(parts):
            raw = parts[parts.index("s") + 1].strip()
        elif parts and parts[-1] not in {"sharing", "link", "init", "filelist"}:
            raw = parts[-1].strip()

    surl = raw[1:] if raw.startswith("1") and len(raw) > 1 else raw
    if not surl or not re.fullmatch(r"[A-Za-z0-9_-]{3,128}", surl):
        raise ProviderUnavailable(f"Could not extract TeraBox share ID (surl) from URL: {url}")
    return host, surl


def _extract_cookies(secrets: dict[str, Any]) -> dict[str, str]:
    cookies: dict[str, str] = {"lang": "en"}
    raw = secrets.get("cookies")
    if isinstance(raw, dict):
        cookies.update({str(k).strip(): str(v).strip() for k, v in raw.items() if k and v is not None})
    elif isinstance(raw, str):
        for part in raw.split(";"):
            if "=" in part:
                k, v = part.split("=", 1)
                if k.strip():
                    cookies[k.strip()] = v.strip()
    ndus = str(secrets.get("ndus") or "").strip()
    if ndus:
        cookies["ndus"] = ndus
    return cookies


def _merge_set_cookies(cookies: dict[str, str], headers: Any) -> None:
    if not headers:
        return
    vals = list(headers.get_all("set-cookie") or []) if hasattr(headers, "get_all") else []
    if not vals and hasattr(headers, "get") and headers.get("set-cookie"):
        vals = [str(headers.get("set-cookie"))]
    for header in vals:
        for seg in re.split(r",(?=\s*[A-Za-z0-9_-]+=)", str(header)):
            first = seg.split(";", 1)[0].strip()
            if "=" in first:
                k, v = first.split("=", 1)
                if k.strip() and k.strip().lower() not in _COOKIE_ATTRS:
                    cookies[k.strip()] = v.strip()


def _headers(secrets: dict[str, Any], cookies: dict[str, str], referer: str) -> dict[str, str]:
    hdrs = {"User-Agent": str(secrets.get("user_agent") or _UA), "Accept": "application/json, text/plain, */*", "Referer": referer}
    if cookies:
        hdrs["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
    return hdrs


def _check_status(status: int, stage: str) -> None:
    if status == 404:
        raise ProviderMappedError(f"TeraBox share not found (HTTP 404 during {stage})", "not_found", 404)
    if status in {429, 509}:
        raise ProviderMappedError(f"TeraBox rate limited (HTTP {status} during {stage})", "rate_limited", int(status))
    if status >= 500:
        raise ProviderMappedError(f"TeraBox transient error (HTTP {status} during {stage})", "transient_network", int(status))
    if status in {401, 403}:
        raise NeedsUser(f"TeraBox access blocked (HTTP {status}). {_SESSION_MSG}", "session_required",
                        {"host": "1024terabox.com", "required_cookies": ["ndus"]})
    if status >= 400:
        raise ProviderUnavailable(f"TeraBox {stage} failed with HTTP {status}")


def _check_errno(payload: dict[str, Any], url: str, surl: str) -> None:
    errno = payload.get("errno")
    if errno in (None, 0, "0"):
        return
    try:
        code = int(errno)
    except (TypeError, ValueError):
        code = -1
    errmsg = str(payload.get("errmsg") or "").strip()
    if code in _NOT_FOUND_ERRNOS:
        raise ProviderMappedError(f"TeraBox share not found or expired (errno={code})", "not_found", 404)
    if code in _PASSWORD_ERRNOS:
        raise NeedsUser("TeraBox share requires an extraction password.", "password",
                        {"url": url, "host": "1024terabox.com", "surl": surl})
    if code in _RATE_LIMIT_ERRNOS:
        raise ProviderMappedError(f"TeraBox rate limited (errno={code})", "rate_limited", 429)
    if code in _AUTH_ERRNOS or any(t in errmsg.lower() for t in ("verify", "captcha", "dragdrop", "login", "cookie")):
        detail = f"errno={code}" + (f", {errmsg}" if errmsg else "")
        raise NeedsUser(f"TeraBox requires verification or a browser session ({detail}). {_SESSION_MSG}",
                        "session_required", {"url": url, "host": "1024terabox.com", "errno": code, "required_cookies": ["ndus"]})
    raise ProviderUnavailable(f"TeraBox API error (errno={code}" + (f": {errmsg})" if errmsg else ")"))


def _fetch_landing(surl: str, secrets: dict[str, Any], cookies: dict[str, str], jar: str) -> tuple[str, str]:
    referer = f"{_API_ORIGIN}/sharing/link?surl={urllib.parse.quote(surl)}"
    hdrs = {**_headers(secrets, cookies, _API_ORIGIN + "/"), "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"}
    resp = http_client.get(referer, headers=hdrs, timeout=15, session_key=jar)
    _check_status(int(resp.status), "landing")
    _merge_set_cookies(cookies, getattr(resp, "headers", None))
    body = resp.read(1024 * 1024).decode("utf-8", "replace")
    js_token = next((m.group(1) for p in _JS_TOKEN_PATS if (m := p.search(body))), "")
    return js_token, referer


def _fetch_list_page(
    surl: str, js_token: str, referer: str, secrets: dict[str, Any], cookies: dict[str, str],
    jar: str, *, dir_path: str | None, page: int, url: str,
) -> dict[str, Any]:
    params: dict[str, Any] = {
        "app_id": 250528, "web": 1, "channel": "dubox", "clienttype": 0,
        "shorturl": surl, "page": page, "num": _PAGE_SIZE, "order": "name", "desc": 0,
    }
    if js_token:
        params["jsToken"] = js_token
    params.update({"root": 1} if dir_path is None else {"root": 0, "dir": dir_path})
    pwd = str(secrets.get("password") or secrets.get("pwd") or "").strip()
    if pwd:
        params["pwd"] = pwd

    endpoint = f"{_API_ORIGIN}/share/list?{urllib.parse.urlencode(params)}"
    resp = http_client.get(endpoint, headers=_headers(secrets, cookies, referer), timeout=15, session_key=jar)
    _check_status(int(resp.status), "share/list")
    _merge_set_cookies(cookies, getattr(resp, "headers", None))
    try:
        payload = json.loads(resp.read(2 * 1024 * 1024).decode("utf-8", "replace"))
    except json.JSONDecodeError as exc:
        raise NeedsUser(f"TeraBox returned a non-JSON response (possible anti-bot challenge). {_SESSION_MSG}",
                        "session_required", {"url": url, "host": "1024terabox.com", "required_cookies": ["ndus"]}) from exc
    if not isinstance(payload, dict):
        raise ProviderUnavailable("TeraBox returned unexpected payload type")
    _check_errno(payload, url, surl)
    return payload


def enumerate(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    """Enumerate all folders and files in a TeraBox public share link."""
    secrets = dict(secrets or {})
    _, surl = parse_surl(url)
    cookies = _extract_cookies(secrets)
    jar = f"terabox:{surl}"
    js_token, referer = _fetch_landing(surl, secrets, cookies, jar)
    dl_headers = {"User-Agent": str(secrets.get("user_agent") or _UA), "Referer": referer}
    items: list[ResolvedItem] = []
    seen_dirs: set[str] = set()
    share_meta: dict[str, Any] = {"surl": surl}

    def walk(dir_path: str | None, parent_id: str | None, parent_rel: str, depth: int) -> None:
        if depth > _MAX_DEPTH:
            return
        for page in range(1, _MAX_PAGES + 1):
            payload = _fetch_list_page(surl, js_token, referer, secrets, cookies, jar,
                                       dir_path=dir_path, page=page, url=url)
            if payload.get("share_id") or payload.get("shareid"):
                share_meta["shareid"] = str(payload.get("share_id") or payload.get("shareid"))
            if payload.get("uk"):
                share_meta["uk"] = str(payload["uk"])
            entries = payload.get("list") or []
            if not isinstance(entries, list):
                break
            for entry in entries:
                if not isinstance(entry, dict) or not str(entry.get("server_filename") or "").strip():
                    continue
                name = str(entry["server_filename"]).strip()
                raw_path = str(entry.get("path") or (f"{parent_rel}/{name}" if parent_rel else f"/{name}")).strip()
                rel_path = raw_path.lstrip("/")
                fs_id = str(entry.get("fs_id") or "").strip()
                is_dir = str(entry.get("isdir", 0)) == "1" or entry.get("isdir") is True
                raw_size = entry.get("size")
                item_id = f"folder:{fs_id or rel_path}" if is_dir else (fs_id or rel_path)
                items.append(ResolvedItem(
                    "terabox", url, name, rel_path,
                    size=None if is_dir else (int(raw_size) if raw_size is not None and str(raw_size).isdigit() else None),
                    direct_url=None if is_dir else (str(entry.get("dlink") or "").strip() or None),
                    headers=dict(dl_headers), cookies=dict(cookies),
                    metadata={"type": "folder" if is_dir else "file", "mode": "tree", "fs_id": fs_id, **share_meta},
                    item_id=item_id, parent_id=parent_id, folder_path=parent_rel,
                ))
                if is_dir and raw_path not in seen_dirs:
                    seen_dirs.add(raw_path)
                    walk(raw_path, item_id, rel_path, depth + 1)
            if len(entries) < _PAGE_SIZE:
                break

    walk(None, None, "", 0)
    return items


def resolve(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    """Resolve downloadable file items (with dlink + headers/cookies) for a TeraBox share."""
    secrets = dict(secrets or {})
    files = [i for i in enumerate(url, secrets) if i.metadata.get("type") == "file"]
    target_id = str(secrets.get("item_id") or secrets.get("fs_id") or "").strip()
    if target_id:
        files = [i for i in files if i.item_id == target_id or i.metadata.get("fs_id") == target_id] or files
    if not files:
        raise ProviderMappedError("TeraBox share contains no downloadable files", "not_found", 404)
    downloadable = [i for i in files if i.direct_url]
    if not downloadable:
        raise NeedsUser(f"TeraBox did not return a direct download link (`dlink`). {_SESSION_MSG}",
                        "session_required", {"url": url, "host": "1024terabox.com", "required_cookies": ["ndus"]})
    return downloadable

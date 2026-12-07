"""Workupload resolver supporting single /file/<id> and multi-file /archive/<id>."""

from __future__ import annotations

import html
import json
import re
import urllib.parse
from typing import Any

from engine import http_client
from engine.errors import NeedsUser, ProviderMappedError, ProviderUnavailable
from engine.models import ResolvedItem

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
_URL_RE = re.compile(r"^/(file|archive|start)/([A-Za-z0-9]+)(?:/start)?/?$", re.I)
_OFFLINE_RE = re.compile(r"(?i)(file\s+not\s+found|archive\s+not\s+found|not\s+available\s+anymore|has\s+been\s+(?:deleted|removed)|file\s+was\s+deleted|404\s+not\s+found)")
_CAPTCHA_RE = re.compile(r"(?i)(are\s+you\s+a\s+human|checking\s+that\s+you\s+are\s+not\s+a\s+robot|url:\s*[\"']/puzzle[\"']|cf-turnstile|h-captcha|g-recaptcha)")
_PASSWORD_RE = re.compile(r'(?i)(<input[^>]+type=["\']password["\']|name=["\']password["\']|enter\s+password|passwort\s+eingeben)')
_SIZE_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(B|Bytes|KB|KiB|MB|MiB|GB|GiB|TB|TiB)\b", re.I)
_COOKIE_ATTRS = frozenset({"path", "domain", "expires", "max-age", "samesite", "secure", "httponly", "priority", "partitioned", "version", "comment"})
_MULT = {"B": 1, "BYTES": 1, "KB": 1024, "KIB": 1024, "MB": 1024**2, "MIB": 1024**2, "GB": 1024**3, "GIB": 1024**3, "TB": 1024**4, "TIB": 1024**4}


def _parse_url(url: str) -> tuple[str, str]:
    parsed = urllib.parse.urlsplit(url)
    if (parsed.hostname or "").lower() not in {"workupload.com", "www.workupload.com"}:
        raise ProviderUnavailable("Invalid Workupload URL")
    m = _URL_RE.match(parsed.path)
    if not m:
        raise ProviderUnavailable("Invalid Workupload URL")
    return ("archive" if m.group(1).lower() == "archive" else "file"), m.group(2)


def _headers(secrets: dict[str, Any], cookies: dict[str, str] | None = None, referer: str | None = None, xhr: bool = False) -> dict[str, str]:
    clearance = secrets.get("clearance") if isinstance(secrets.get("clearance"), dict) else {}
    ua = str(secrets.get("user_agent") or clearance.get("user_agent") or _UA)
    hdrs: dict[str, str] = {"User-Agent": ua, "Accept": "application/json, text/html;q=0.9, */*;q=0.8"}
    if referer:
        hdrs["Referer"] = referer
    if xhr:
        hdrs["X-Requested-With"] = "XMLHttpRequest"
    merged: dict[str, str] = {}
    for src in (clearance.get("cookies"), secrets.get("cookies"), cookies):
        if isinstance(src, dict):
            merged.update({str(k): str(v) for k, v in src.items() if v is not None})
    if isinstance(secrets.get("cookie"), str):
        for pair in secrets["cookie"].split(";"):
            if "=" in pair:
                k, v = pair.split("=", 1)
                merged.setdefault(k.strip(), v.strip())
    if merged:
        hdrs["Cookie"] = "; ".join(f"{k}={v}" for k, v in merged.items())
    return hdrs


def _extract_cookies(headers: Any) -> dict[str, str]:
    raw = [str(v) for v in (headers.get_all("set-cookie") or []) if v] if hasattr(headers, "get_all") else (
        [str(headers.get("set-cookie"))] if hasattr(headers, "get") and headers.get("set-cookie") else []
    )
    out: dict[str, str] = {}
    for hdr in raw:
        for seg in re.split(r",(?=\s*[A-Za-z0-9_-]+=)", hdr):
            first = seg.split(";", 1)[0].strip()
            if "=" in first:
                k, v = first.split("=", 1)
                if k.strip() and k.strip().lower() not in _COOKIE_ATTRS:
                    out[k.strip()] = v.strip()
    return out


def _parse_size(text: str) -> int | None:
    m = _SIZE_RE.search(text or "")
    return int(float(m.group(1).replace(",", ".")) * _MULT.get(m.group(2).upper(), 1)) if m else None


def _clean(raw: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", raw or "")).strip()


def _check_html(url: str, status: int, body: str) -> None:
    if status == 404 or _OFFLINE_RE.search(body):
        raise ProviderMappedError("Workupload: file or archive not found", "not_found", 404)
    if status in {429, 509}:
        raise ProviderMappedError(f"Workupload rate limited (HTTP {status})", "rate_limited", status)
    if status >= 500:
        raise ProviderMappedError(f"Workupload transient error (HTTP {status})", "transient_network", status)
    if _CAPTCHA_RE.search(body):
        raise NeedsUser("Workupload requires human verification", "captcha", {"url": url, "host": "workupload.com"})
    if status >= 400:
        raise ProviderUnavailable(f"Workupload request failed with HTTP {status}")


def _parse_file_meta(body: str, file_id: str) -> tuple[str, int | None]:
    name = ""
    for pat in (
        r'(?is)<td[^>]*>\s*File\s*name\s*</td>\s*<td[^>]*>(.*?)</td>',
        r'(?is)<div[^>]+class="[^"]*file-?name[^"]*"[^>]*>(.*?)</div>',
        r'(?is)<h1[^>]*>(.*?)</h1>',
        r'(?is)<title[^>]*>\s*(?:Download\s+)?(.*?)(?:\s*[-–|]\s*workupload.*?)?</title>',
    ):
        m = re.search(pat, body)
        if m and (cand := _clean(m.group(1))) and cand.lower() not in {"workupload", "download"}:
            name = cand
            break
    sm = re.search(r'(?is)<td[^>]*>\s*(?:File\s*)?Size\s*</td>\s*<td[^>]*>(.*?)</td>', body)
    return name or f"workupload_{file_id}", _parse_size(_clean(sm.group(1))) if sm else _parse_size(body)


def _parse_archive(body: str, archive_id: str) -> tuple[str, list[dict[str, Any]]]:
    tm = re.search(r'(?is)<h1[^>]*>(.*?)</h1>', body) or re.search(r'(?is)<title[^>]*>\s*(?:Download\s+)?(.*?)(?:\s*[-–|]\s*workupload.*?)?</title>', body)
    folder = _clean(tm.group(1)) if tm else ""
    if not folder or folder.lower() in {"workupload", "download", "archive"}:
        folder = f"workupload_{archive_id}"
    entries, seen = [], set()
    link_re = re.compile(r'href=["\'](?:https?://(?:www\.)?workupload\.com)?/file/([A-Za-z0-9]+)["\'][^>]*>(.*?)</a>', re.I | re.S)
    for row in re.findall(r'(?is)<tr[^>]*>.*?</tr>', body):
        lm = link_re.search(row)
        if lm and lm.group(1) not in seen:
            seen.add(lm.group(1))
            entries.append({"id": lm.group(1), "name": _clean(lm.group(2)) or f"workupload_{lm.group(1)}", "size": _parse_size(_clean(row))})
    if not entries:
        for fid, label in link_re.findall(body):
            if fid not in seen:
                seen.add(fid)
                entries.append({"id": fid, "name": _clean(label) or f"workupload_{fid}", "size": None})
    return folder, entries


def _fetch_page(url: str, secrets: dict[str, Any], cookies: dict[str, str], jar: str) -> str:
    resp = http_client.get(url, headers=_headers(secrets, cookies), timeout=15, session_key=jar)
    cookies.update(_extract_cookies(resp.headers))
    body = resp.read(2 * 1024 * 1024).decode("utf-8", "replace")
    _check_html(url, int(resp.status), body)
    if _PASSWORD_RE.search(body):
        pw = str(secrets.get("password") or "").strip()
        if not pw:
            raise NeedsUser("Workupload link requires a password", "password", {"url": url, "host": "workupload.com"})
        post = http_client.post(url, data={"password": pw}, headers={**_headers(secrets, cookies, referer=url), "Content-Type": "application/x-www-form-urlencoded"}, timeout=15, session_key=jar)
        cookies.update(_extract_cookies(post.headers))
        body = post.read(2 * 1024 * 1024).decode("utf-8", "replace")
        _check_html(url, int(post.status), body)
        if _PASSWORD_RE.search(body):
            raise NeedsUser("Workupload password was rejected", "password", {"url": url, "host": "workupload.com"})
    return body


def _get_download_url(kind: str, item_id: str, secrets: dict[str, Any], cookies: dict[str, str], jar: str) -> str:
    start_url = f"https://workupload.com/start/{item_id}" if kind == "file" else f"https://workupload.com/archive/{item_id}/start"
    sresp = http_client.get(start_url, headers=_headers(secrets, cookies, referer=f"https://workupload.com/{kind}/{item_id}"), timeout=15, session_key=jar)
    cookies.update(_extract_cookies(sresp.headers))
    _check_html(start_url, int(sresp.status), sresp.read(512 * 1024).decode("utf-8", "replace"))
    aresp = http_client.get(f"https://workupload.com/api/{kind}/getDownloadServer/{item_id}", headers=_headers(secrets, cookies, referer=start_url, xhr=True), timeout=15, session_key=jar)
    cookies.update(_extract_cookies(aresp.headers))
    raw = aresp.read(512 * 1024).decode("utf-8", "replace")
    if _CAPTCHA_RE.search(raw):
        raise NeedsUser("Workupload requires human verification", "captcha", {"url": start_url, "host": "workupload.com"})
    if int(aresp.status) == 404:
        raise ProviderMappedError("Workupload: file or archive not found", "not_found", 404)
    try:
        payload = json.loads(raw)
    except Exception as exc:
        raise ProviderUnavailable(f"Workupload API returned non-JSON response: {exc}") from exc
    data = payload.get("data") if isinstance(payload, dict) else None
    direct = (data.get("url") if isinstance(data, dict) else None) or (payload.get("url") if isinstance(payload, dict) else None)
    if not direct:
        raise ProviderUnavailable("Workupload API did not return a download URL")
    return str(direct)


def _selected_ids(val: Any) -> set[str] | None:
    if val is None:
        return None
    if isinstance(val, str):
        return {p.strip() for p in val.split(",") if p.strip()}
    return {str(p) for p in val if str(p)} if isinstance(val, (list, tuple, set)) else None


def enumerate(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    secrets, cookies = dict(secrets or {}), {}
    kind, item_id = _parse_url(url)
    page_url = f"https://workupload.com/{kind}/{item_id}"
    body = _fetch_page(page_url, secrets, cookies, f"workupload:{item_id}")
    if kind == "file":
        name, size = _parse_file_meta(body, item_id)
        return [ResolvedItem("workupload", page_url, name, name, size=size, item_id=item_id, metadata={"type": "file", "file_id": item_id, "mode": "tree"})]
    folder, entries = _parse_archive(body, item_id)
    fid_root = f"folder:{item_id}"
    items = [ResolvedItem("workupload", page_url, folder, folder, item_id=fid_root, folder_path=folder, metadata={"type": "folder", "archive_id": item_id, "mode": "tree"})]
    for e in entries:
        items.append(ResolvedItem("workupload", f"https://workupload.com/file/{e['id']}", e["name"], f"{folder}/{e['name']}", size=e.get("size"), item_id=e["id"], parent_id=fid_root, folder_path=folder, metadata={"type": "file", "file_id": e["id"], "archive_id": item_id, "parent_id": fid_root, "mode": "tree"}))
    return items


def resolve(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    secrets, cookies = dict(secrets or {}), {}
    kind, item_id = _parse_url(url)
    jar, page_url, ua = f"workupload:{item_id}", f"https://workupload.com/{kind}/{item_id}", _headers(secrets)["User-Agent"]
    body = _fetch_page(page_url, secrets, cookies, jar)
    if kind == "file":
        name, size = _parse_file_meta(body, item_id)
        direct = _get_download_url("file", item_id, secrets, cookies, jar)
        return [ResolvedItem("workupload", page_url, name, name, size=size, direct_url=direct, headers={"Referer": page_url, "User-Agent": ua}, cookies=dict(cookies), item_id=item_id, metadata={"type": "file", "file_id": item_id})]
    folder, entries = _parse_archive(body, item_id)
    selected = _selected_ids(secrets.get("selected_item_ids"))
    if selected is not None and not selected:
        raise NeedsUser("No Workupload files are selected", "file_selection")
    fid_root, out = f"folder:{item_id}", []
    for e in entries:
        if selected is not None and e["id"] not in selected:
            continue
        furl = f"https://workupload.com/file/{e['id']}"
        direct = _get_download_url("file", e["id"], secrets, cookies, jar)
        out.append(ResolvedItem("workupload", furl, e["name"], f"{folder}/{e['name']}", size=e.get("size"), direct_url=direct, headers={"Referer": furl, "User-Agent": ua}, cookies=dict(cookies), item_id=e["id"], parent_id=fid_root, folder_path=folder, metadata={"type": "file", "file_id": e["id"], "archive_id": item_id, "parent_id": fid_root}))
    if not out and not entries:
        direct = _get_download_url("archive", item_id, secrets, cookies, jar)
        zname = folder if folder.lower().endswith(".zip") else f"{folder}.zip"
        return [ResolvedItem("workupload", page_url, zname, zname, direct_url=direct, headers={"Referer": page_url, "User-Agent": ua}, cookies=dict(cookies), item_id=item_id, metadata={"type": "file", "archive_id": item_id})]
    if not out:
        raise ProviderUnavailable("Workupload archive contains no selected downloadable files")
    return out


def refresh(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    return resolve(url, secrets)

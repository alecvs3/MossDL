"""TransferNow resolver supporting multi-file /dl/<id> transfers via API v1 or web SSR."""

from __future__ import annotations

import builtins
import json
import os
import re
import urllib.parse
from typing import Any

from engine import http_client
from engine.errors import NeedsUser, ProviderMappedError, ProviderUnavailable
from engine.models import ResolvedItem

_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
_PATH_RE = re.compile(r"^/(?:[a-z]{2}/)?dl/([A-Za-z0-9_-]+)(?:/([A-Za-z0-9_-]+))?/?$", re.I)
_OFFLINE_URL_RE = re.compile(r"(?i)/(?:notfound|not-found|expired|deleted)(?:[/?#]|$)")
_OFFLINE_HTML_RE = re.compile(r'(?i)(transfer\s+not\s+found|transfer\s+(?:has\s+)?expired|no\s+longer\s+available|transfer\s+has\s+been\s+deleted|"s"\s*:\s*"notfound")')
_CAPTCHA_RE = re.compile(r"(?i)(cf-turnstile|h-captcha|g-recaptcha|are\s+you\s+a\s+human)")
_PASSWORD_RE = re.compile(r'(?i)("isPasswordProtected"\s*:\s*true|"passwordRequired"\s*:\s*true|enter\s+(?:the\s+)?password|<input[^>]+type=["\']password["\'][^>]+transfer)')


def _parse_url(url: str) -> tuple[str, str]:
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    if not (host == "transfernow.net" or host.endswith(".transfernow.net")):
        raise ProviderUnavailable("Invalid TransferNow URL")
    m = _PATH_RE.match(parsed.path)
    if not m:
        raise ProviderUnavailable("Invalid TransferNow URL")
    return m.group(1), m.group(2) or ""


def _api_key(secrets: dict[str, Any]) -> str:
    return str(secrets.get("api_key") or secrets.get("transfernow_api_key") or os.environ.get("TRANSFERNOW_API_KEY") or "").strip()


def _headers(secrets: dict[str, Any], api_key: str = "") -> dict[str, str]:
    hdrs = {"User-Agent": str(secrets.get("user_agent") or _UA), "Accept": "application/json, text/html;q=0.9, */*;q=0.8"}
    if api_key:
        hdrs["x-api-key"] = api_key
    if isinstance(secrets.get("cookie"), str):
        hdrs["Cookie"] = secrets["cookie"]
    return hdrs


def _check_status(status: int, label: str) -> None:
    if status in {404, 410}:
        raise ProviderMappedError(f"TransferNow: {label} not found or expired", "not_found", 404)
    if status in {429, 509}:
        raise ProviderMappedError(f"TransferNow rate limited (HTTP {status})", "rate_limited", status)
    if status >= 500:
        raise ProviderMappedError(f"TransferNow transient error (HTTP {status})", "transient_network", status)


def _find_transfer_dict(node: Any) -> dict[str, Any] | None:
    if isinstance(node, dict):
        files = node.get("files")
        if isinstance(files, list) and files and isinstance(files[0], dict) and ("name" in files[0] or "id" in files[0]):
            return node
        for v in node.values():
            if found := _find_transfer_dict(v):
                return found
    elif isinstance(node, list):
        for item in node:
            if found := _find_transfer_dict(item):
                return found
    return None


def _extract_embedded(body: str) -> dict[str, Any] | None:
    if body.lstrip().startswith("{"):
        try:
            data = json.loads(body)
            if isinstance(data, dict) and isinstance(data.get("files"), list):
                return data
        except Exception:
            pass
    nd = re.search(r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>', body, re.I | re.S)
    if nd:
        try:
            if found := _find_transfer_dict(json.loads(nd.group(1))):
                return found
        except Exception:
            pass
    dec = json.JSONDecoder()
    for chunk in re.findall(r'self\.__next_f\.push\(\[1,"((?:\\.|[^"\\])*)"\]\)', body):
        if "files" not in chunk:
            continue
        try:
            text = json.loads(f'"{chunk}"')
        except Exception:
            continue
        for m in re.finditer(r'\{[^{}]*"files"\s*:\s*\[', text):
            try:
                obj, _ = dec.raw_decode(text[m.start():])
                if isinstance(obj, dict) and isinstance(obj.get("files"), list):
                    return obj
            except Exception:
                continue
    return None


def _fetch_transfer(url: str, transfer_id: str, secrets: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    key, jar = _api_key(secrets), f"transfernow:{transfer_id}"
    if key:
        resp = http_client.get(f"https://api.transfernow.net/v1/transfers/{transfer_id}", headers=_headers(secrets, key), timeout=20, session_key=jar)
        _check_status(int(resp.status), "transfer")
        if int(resp.status) in {401, 403}:
            raise NeedsUser("TransferNow API authentication or password required", "account", {"url": url, "host": "transfernow.net"})
        try:
            return json.loads(resp.read(2 * 1024 * 1024).decode("utf-8", "replace")), True
        except Exception as exc:
            raise ProviderUnavailable(f"TransferNow API returned invalid JSON: {exc}") from exc
    resp = http_client.get(url, headers=_headers(secrets), timeout=20, session_key=jar)
    final_url = resp.geturl() if hasattr(resp, "geturl") else ""
    body = resp.read(4 * 1024 * 1024).decode("utf-8", "replace")
    _check_status(int(resp.status), "transfer")
    if _OFFLINE_URL_RE.search(final_url or "") or _OFFLINE_HTML_RE.search(body):
        raise ProviderMappedError("TransferNow: transfer not found or expired", "not_found", 404)
    if _CAPTCHA_RE.search(body):
        raise NeedsUser("TransferNow requires human verification", "captcha", {"url": url, "host": "transfernow.net"})
    if _PASSWORD_RE.search(body) and not secrets.get("password"):
        raise NeedsUser("TransferNow transfer requires a password", "password", {"url": url, "host": "transfernow.net"})
    data = _extract_embedded(body)
    if not data:
        raise ProviderUnavailable("TransferNow transfer metadata could not be extracted")
    if data.get("isPasswordProtected") and not secrets.get("password") and not any(f.get("url") or f.get("downloadUrl") for f in data.get("files") or []):
        raise NeedsUser("TransferNow transfer requires a password", "password", {"url": url, "host": "transfernow.net"})
    return data, False


def _resolve_file_url(transfer_id: str, entry: dict[str, Any], secrets: dict[str, Any], via_api: bool) -> str:
    if direct := (entry.get("url") or entry.get("downloadUrl") or entry.get("download_url")):
        return str(direct)
    fid = str(entry.get("id") or "")
    if not via_api or not fid:
        raise ProviderUnavailable(f"TransferNow file {fid or entry.get('name', '?')} has no direct download URL")
    endpoint = f"https://api.transfernow.net/v1/transfers/{transfer_id}/files/{fid}"
    if pw := str(secrets.get("password") or "").strip():
        endpoint = f"{endpoint}?{urllib.parse.urlencode({'password': pw})}"
    resp = http_client.get(endpoint, headers=_headers(secrets, _api_key(secrets)), timeout=20, session_key=f"transfernow:{transfer_id}")
    _check_status(int(resp.status), f"file {fid}")
    if int(resp.status) in {401, 403}:
        raise NeedsUser("TransferNow file requires a valid password", "password", {"host": "transfernow.net"})
    payload = json.loads(resp.read(512 * 1024).decode("utf-8", "replace"))
    if not (isinstance(payload, dict) and payload.get("url")):
        raise ProviderUnavailable(f"TransferNow API did not return a download URL for file {fid}")
    return str(payload["url"])


def _selected_ids(val: Any) -> set[str] | None:
    if val is None:
        return None
    if isinstance(val, str):
        return {p.strip() for p in val.split(",") if p.strip()}
    return {str(p) for p in val if str(p)} if isinstance(val, (list, tuple, set)) else None


def _paths(data: dict[str, Any], transfer_id: str, entry: dict[str, Any], name: str) -> tuple[str, str, str]:
    root = next((str(data[k]).strip() for k in ("subject", "name", "title") if str(data.get(k) or "").strip()), f"transfernow_{transfer_id}")
    sub = str(entry.get("relativePath") or entry.get("path") or "").strip().strip("/")
    if sub.endswith(name):
        sub = sub[: -len(name)].strip("/")
    folder_path = f"{root}/{sub}".strip("/") if sub else root
    return root, folder_path, f"{folder_path}/{name}".strip("/")


def enumerate(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    secrets = dict(secrets or {})
    transfer_id, _ = _parse_url(url)
    data, _ = _fetch_transfer(url, transfer_id, secrets)
    files = [f for f in (data.get("files") or []) if isinstance(f, dict)]
    if not files:
        raise ProviderUnavailable("TransferNow transfer contains no files")
    root = next((str(data[k]).strip() for k in ("subject", "name", "title") if str(data.get(k) or "").strip()), f"transfernow_{transfer_id}")
    fid_root = f"folder:{transfer_id}"
    items = [ResolvedItem("transfernow", url, root, root, item_id=fid_root, folder_path=root, metadata={"type": "folder", "transfer_id": transfer_id, "mode": "tree"})]
    for idx, entry in builtins.enumerate(files):
        fid, fname = str(entry.get("id") or f"file-{idx}"), str(entry.get("name") or f"file-{idx}")
        size = int(entry["size"]) if entry.get("size") is not None else None
        _, fpath, rpath = _paths(data, transfer_id, entry, fname)
        items.append(ResolvedItem("transfernow", url, fname, rpath, size=size, item_id=fid, parent_id=fid_root, folder_path=fpath, metadata={"type": "file", "file_id": fid, "transfer_id": transfer_id, "parent_id": fid_root, "mode": "tree"}))
    return items


def resolve(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    secrets = dict(secrets or {})
    transfer_id, _ = _parse_url(url)
    selected = _selected_ids(secrets.get("selected_item_ids"))
    if selected is not None and not selected:
        raise NeedsUser("No TransferNow files are selected", "file_selection")
    data, via_api = _fetch_transfer(url, transfer_id, secrets)
    files = [f for f in (data.get("files") or []) if isinstance(f, dict)]
    if not files:
        raise ProviderUnavailable("TransferNow transfer contains no downloadable files")
    fid_root, ua, out = f"folder:{transfer_id}", _headers(secrets)["User-Agent"], []
    for idx, entry in builtins.enumerate(files):
        fid = str(entry.get("id") or f"file-{idx}")
        if selected is not None and fid not in selected:
            continue
        fname = str(entry.get("name") or fid)
        size = int(entry["size"]) if entry.get("size") is not None else None
        direct = _resolve_file_url(transfer_id, entry, secrets, via_api)
        _, fpath, rpath = _paths(data, transfer_id, entry, fname)
        out.append(ResolvedItem("transfernow", url, fname, rpath, size=size, direct_url=direct, headers={"Referer": "https://www.transfernow.net", "User-Agent": ua}, item_id=fid, parent_id=fid_root, folder_path=fpath, metadata={"type": "file", "file_id": fid, "transfer_id": transfer_id, "parent_id": fid_root}))
    if not out:
        raise ProviderUnavailable("TransferNow transfer contains no selected downloadable files")
    return out


def refresh(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    return resolve(url, secrets)

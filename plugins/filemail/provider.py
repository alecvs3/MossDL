"""Filemail resolver and directory enumerator."""

from __future__ import annotations

import builtins
from datetime import datetime
import json
import posixpath
import re
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from engine import route_http
from engine.errors import NeedsUser, ProviderMappedError, ProviderUnavailable
from engine.models import ResolvedItem

PROVIDER_ID = "filemail"
_PATH_ID_RE = re.compile(r"^/(?:d|t)/([A-Za-z0-9_-]{4,})(?:/.*)?$")
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"
_NOT_FOUND = frozenset({"invalidparameter", "transfernotfound", "transferexpired", "notfound", "deleted", "expired"})
_PASSWORD = frozenset({"passwordrequired", "wrongpassword", "invalidpassword", "unauthorized"})


def _extract_id(url: str) -> str | None:
    parsed = urllib.parse.urlsplit(url)
    if (parsed.hostname or "").lower() not in {"filemail.com", "www.filemail.com", "app.filemail.com"}:
        return None
    match = _PATH_ID_RE.match(parsed.path.rstrip("/") or "/")
    if match:
        return match.group(1)
    return urllib.parse.parse_qs(parsed.query).get("transferid", [""])[0].strip() or None


def _resolve_transfer_id(url: str, secrets: dict[str, Any]) -> str:
    direct = _extract_id(url)
    if direct:
        return direct
    parsed = urllib.parse.urlsplit(url)
    if (parsed.hostname or "").lower() != "fil.email" or not parsed.path.strip("/"):
        raise ProviderUnavailable("Invalid Filemail URL")
    req = urllib.request.Request(url, headers={"User-Agent": str(secrets.get("user_agent") or _UA)})
    try:
        with route_http.urlopen(req, timeout=15) as resp:
            final_url = resp.geturl()
    except urllib.error.HTTPError as exc:
        if int(exc.code) in {404, 410}:
            raise ProviderMappedError("Filemail short link not found or expired", "not_found", 404) from exc
        final_url = getattr(exc, "url", "") or ""
    except Exception as exc:
        raise ProviderUnavailable(f"Could not resolve fil.email redirect: {exc}") from exc
    resolved = _extract_id(final_url)
    if not resolved:
        raise ProviderMappedError("Filemail short link did not resolve to a transfer", "not_found", 404)
    return resolved


def _normalize_relpath(raw_name: str, fallback: str) -> str:
    cleaned = raw_name.replace("\\", "/").strip().lstrip("/")
    parts = [p for p in posixpath.normpath(cleaned).split("/") if p not in {"", ".", ".."}]
    return "/".join(parts) if parts else fallback


def _parse_expiry(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value.strip():
        try:
            return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def _selected_ids(value: Any) -> set[str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        return {part.strip() for part in value.split(",") if part.strip()}
    if isinstance(value, (list, tuple, set)):
        return {str(part) for part in value if str(part)}
    raise ValueError("selected_item_ids must be an array or comma-separated string")


def _needs_password(url: str, message: str = "Password required") -> NeedsUser:
    return NeedsUser(message, "password", {"action": "password", "url": url, "host": "filemail.com", "message": message})


def _classify_error(url: str, status: int, payload: dict[str, Any] | None) -> None:
    p = payload or {}
    resp_status = str(p.get("responsestatus") or p.get("responsestatusstring") or "").strip().lower()
    err_msg = str(p.get("errormessage") or p.get("message") or "").strip()
    lower_msg = err_msg.lower()
    if status == 401 or resp_status in _PASSWORD or "password" in lower_msg:
        raise _needs_password(url, err_msg or "Password required")
    if (status in {404, 410} or p.get("errorcode") == 1002 or resp_status in _NOT_FOUND
            or any(tok in lower_msg for tok in ("wrong transferid", "not found", "expired", "deleted"))):
        raise ProviderMappedError(err_msg or "Filemail transfer not found or expired", "not_found", 404)
    if status in {429, 509}:
        raise ProviderMappedError(f"Filemail rate limited (HTTP {status})", "rate_limited", status)
    if status >= 500:
        raise ProviderMappedError(f"Filemail server error (HTTP {status})", "transient_network", status)
    if status >= 400:
        raise ProviderUnavailable(err_msg or f"Filemail API failed with HTTP {status}")


def _fetch_transfer(transfer_id: str, url: str, secrets: dict[str, Any]) -> dict[str, Any]:
    pw = str(secrets.get("password") or urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("password", [""])[0] or "")
    query = {"transferid": transfer_id, **({"password": pw} if pw else {})}
    endpoint = f"https://www.filemail.com/api/transfer/get?{urllib.parse.urlencode(query)}"
    headers = {
        "User-Agent": str(secrets.get("user_agent") or _UA),
        "Accept": "application/json",
        "Referer": f"https://www.filemail.com/d/{transfer_id}",
    }
    if secrets.get("api_key"):
        headers["x-api-key"] = str(secrets["api_key"])
    try:
        with route_http.urlopen(urllib.request.Request(endpoint, headers=headers), timeout=20) as resp:
            status, body = int(getattr(resp, "status", 200) or 200), resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        try:
            err_payload = json.loads(exc.read().decode("utf-8", "replace"))
        except json.JSONDecodeError:
            err_payload = None
        _classify_error(url, int(exc.code), err_payload if isinstance(err_payload, dict) else None)
        raise ProviderUnavailable(f"Filemail API failed with HTTP {exc.code}") from exc
    try:
        payload = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ProviderMappedError("Filemail transfer not found or invalid response", "not_found", 404) from exc
    if not isinstance(payload, dict):
        raise ProviderUnavailable("Unexpected Filemail API response")
    resp_status = str(payload.get("responsestatus") or payload.get("responsestatusstring") or "").strip().lower()
    if resp_status and resp_status not in {"ok", "success"}:
        _classify_error(url, status, payload)
    transfer = payload.get("transfer") if isinstance(payload.get("transfer"), dict) else payload
    if transfer.get("passwordprotected") and not transfer.get("files"):
        raise _needs_password(url)
    if transfer.get("expired") or transfer.get("deleted"):
        raise ProviderMappedError("Filemail transfer expired or deleted", "not_found", 404)
    return transfer


def _extract_entries(transfer_id: str, transfer: dict[str, Any]) -> tuple[str, float | None, list[dict[str, Any]]]:
    raw_files = transfer.get("files") if isinstance(transfer.get("files"), list) else []
    expires_at = _parse_expiry(transfer.get("expirationdate") or transfer.get("expires"))
    root_name = _normalize_relpath(str(transfer.get("subject") or f"filemail-{transfer_id}").strip(), f"filemail-{transfer_id}").split("/")[0]
    entries: list[dict[str, Any]] = []
    for idx, entry in builtins.enumerate(raw_files):
        if not isinstance(entry, dict) or not str(entry.get("downloadurl") or "").strip():
            continue
        file_id = str(entry.get("fileid") or entry.get("id") or f"{transfer_id}-{idx + 1}")
        rel_path = _normalize_relpath(str(entry.get("filename") or entry.get("name") or file_id), file_id)
        size_val, md5 = entry.get("filesize", entry.get("size")), str(entry.get("md5") or "").strip()
        entries.append({
            "id": file_id, "name": posixpath.basename(rel_path), "rel_path": rel_path,
            "size": int(size_val) if isinstance(size_val, (int, float)) else None,
            "direct_url": str(entry["downloadurl"]).strip(), "checksum": f"md5:{md5}" if md5 else None,
        })
    if not entries:
        raise ProviderMappedError("Filemail transfer contains no downloadable files", "not_found", 404)
    return root_name, expires_at, entries


def _build_tree(url: str, transfer_id: str, root_name: str, expires_at: float | None,
                entries: list[dict[str, Any]]) -> list[ResolvedItem]:
    if len(entries) == 1 and "/" not in entries[0]["rel_path"]:
        e = entries[0]
        return [ResolvedItem(
            provider=PROVIDER_ID, source_url=url, display_name=e["name"], relative_path=e["rel_path"],
            size=e["size"], direct_url=e["direct_url"], expires_at=expires_at, checksum=e["checksum"],
            item_id=e["id"], metadata={"type": "file", "mode": "tree", "node": e["id"], "transfer_id": transfer_id},
        )]

    root_id = f"folder:{transfer_id}"
    items: list[ResolvedItem] = [ResolvedItem(
        provider=PROVIDER_ID, source_url=url, display_name=root_name, relative_path=root_name,
        size=None, direct_url=None, expires_at=expires_at, item_id=root_id,
        metadata={"type": "folder", "mode": "tree", "node": root_id, "parent_id": None, "transfer_id": transfer_id},
    )]
    seen: dict[str, str] = {"": root_id}
    for e in entries:
        parts, parent_id, prefix = e["rel_path"].split("/"), root_id, ""
        for part in parts[:-1]:
            prefix = f"{prefix}/{part}".lstrip("/")
            if prefix not in seen:
                fid = f"folder:{transfer_id}:{prefix}"
                seen[prefix] = fid
                items.append(ResolvedItem(
                    provider=PROVIDER_ID, source_url=url, display_name=part,
                    relative_path=f"{root_name}/{prefix}", size=None, direct_url=None,
                    expires_at=expires_at, item_id=fid, parent_id=parent_id,
                    metadata={"type": "folder", "mode": "tree", "node": fid, "parent_id": parent_id, "transfer_id": transfer_id},
                ))
            parent_id = seen[prefix]
        items.append(ResolvedItem(
            provider=PROVIDER_ID, source_url=url, display_name=e["name"],
            relative_path=f"{root_name}/{e['rel_path']}", size=e["size"], direct_url=e["direct_url"],
            expires_at=expires_at, checksum=e["checksum"], item_id=e["id"], parent_id=parent_id,
            metadata={"type": "file", "mode": "tree", "node": e["id"], "parent_id": parent_id, "transfer_id": transfer_id},
        ))
    return items


def enumerate(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    secrets = dict(secrets or {})
    transfer_id = _resolve_transfer_id(url, secrets)
    transfer = _fetch_transfer(transfer_id, url, secrets)
    root_name, expires_at, entries = _extract_entries(transfer_id, transfer)
    return _build_tree(url, transfer_id, root_name, expires_at, entries)


def resolve(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    secrets = dict(secrets or {})
    selected = _selected_ids(secrets.get("selected_item_ids"))
    if selected is not None and not selected:
        raise NeedsUser("No Filemail files are selected", "file_selection")
    files = [i for i in enumerate(url, secrets) if i.metadata.get("type") == "file"]
    if selected is not None:
        files = [i for i in files if i.item_id in selected]
    if not files:
        raise ProviderUnavailable("Filemail transfer contains no selected downloadable files")
    return files


def refresh(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    return resolve(url, secrets)

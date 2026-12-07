"""SwissTransfer resolver and directory enumerator."""

from __future__ import annotations

import base64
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

PROVIDER_ID = "swisstransfer"
_LINK_RE = re.compile(r"^/d/([0-9a-fA-F-]{8,})(?:/.*)?$")
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"


def _parse_link_uuid(url: str) -> str:
    parsed = urllib.parse.urlsplit(url)
    if (parsed.hostname or "").lower() not in {"swisstransfer.com", "www.swisstransfer.com"}:
        raise ProviderUnavailable("Invalid SwissTransfer URL")
    match = _LINK_RE.match(parsed.path.rstrip("/") or "/")
    if not match:
        raise ProviderUnavailable("Invalid SwissTransfer link URL")
    return match.group(1)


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
    return NeedsUser(message, "password", {
        "action": "password", "url": url, "host": "swisstransfer.com", "message": message,
    })


def _fetch_transfer(link_uuid: str, url: str, secrets: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    endpoint = f"https://www.swisstransfer.com/api/links/{link_uuid}"
    headers = {
        "User-Agent": str(secrets.get("user_agent") or _UA),
        "Accept": "application/json",
        "Referer": f"https://www.swisstransfer.com/d/{link_uuid}",
        "Origin": "https://www.swisstransfer.com",
    }
    raw_pw = str(secrets.get("password") or urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get("password", [""])[0] or "")
    dl_headers: dict[str, str] = {}
    if raw_pw:
        auth_token = base64.b64encode(raw_pw.encode("utf-8")).decode("ascii")
        headers["Authorization"] = auth_token
        dl_headers["Authorization"] = auth_token
    try:
        with route_http.urlopen(urllib.request.Request(endpoint, headers=headers), timeout=20) as resp:
            body = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        status = int(exc.code)
        if status in {401, 403}:
            raise _needs_password(url) from exc
        if status in {404, 410}:
            raise ProviderMappedError("SwissTransfer link not found or expired", "not_found", 404) from exc
        if status in {429, 509}:
            raise ProviderMappedError(f"SwissTransfer rate limited (HTTP {status})", "rate_limited", status) from exc
        if status >= 500:
            raise ProviderMappedError(f"SwissTransfer server error (HTTP {status})", "transient_network", status) from exc
        raise ProviderUnavailable(f"SwissTransfer API failed with HTTP {status}") from exc
    try:
        payload = json.loads(body)
    except json.JSONDecodeError as exc:
        raise ProviderMappedError("SwissTransfer link not found or expired", "not_found", 404) from exc
    if not isinstance(payload, dict):
        raise ProviderUnavailable("Unexpected SwissTransfer API response")

    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    kind = str(payload.get("type") or data.get("type") or "").lower()
    if kind == "need_password" or (data.get("isProtected") and not (data.get("container") or {}).get("files")):
        raise _needs_password(url)
    if kind in {"expired", "deleted", "not_found"} or str(data.get("status") or "").lower() in {"expired", "deleted"}:
        raise ProviderMappedError("SwissTransfer link expired or deleted", "not_found", 404)
    if data.get("downloadCounterCredit") == 0:
        raise ProviderMappedError("SwissTransfer download limit reached", "not_found", 404)
    return data, dl_headers


def _extract_entries(link_uuid: str, data: dict[str, Any]) -> tuple[str, float | None, list[dict[str, Any]]]:
    container = data.get("container") if isinstance(data.get("container"), dict) else {}
    download_host = str(data.get("downloadHost") or "www.swisstransfer.com").strip()
    raw_files = container.get("files") if isinstance(container.get("files"), list) else data.get("files")
    if not isinstance(raw_files, list) or not raw_files:
        raise ProviderMappedError("SwissTransfer link contains no downloadable files", "not_found", 404)

    expires_at = _parse_expiry(data.get("expiredDate") or container.get("expiredDate"))
    root_name = str(container.get("name") or data.get("linkName") or f"swisstransfer-{link_uuid[:8]}").strip()
    root_name = _normalize_relpath(root_name, f"swisstransfer-{link_uuid[:8]}").split("/")[0]
    entries: list[dict[str, Any]] = []
    for idx, entry in builtins.enumerate(raw_files):
        if not isinstance(entry, dict):
            continue
        file_uuid = str(entry.get("UUID") or entry.get("uuid") or f"file-{idx + 1}")
        rel_path = _normalize_relpath(str(entry.get("fileName") or entry.get("name") or file_uuid), file_uuid)
        size_val = entry.get("fileSizeInBytes", entry.get("size"))
        entries.append({
            "id": file_uuid,
            "name": posixpath.basename(rel_path),
            "rel_path": rel_path,
            "size": int(size_val) if isinstance(size_val, (int, float)) else None,
            "direct_url": f"https://{download_host}/api/download/{link_uuid}/{file_uuid}",
        })
    if not entries:
        raise ProviderMappedError("SwissTransfer link contains no downloadable files", "not_found", 404)
    return root_name, expires_at, entries


def _build_tree(url: str, link_uuid: str, root_name: str, expires_at: float | None,
                entries: list[dict[str, Any]], dl_headers: dict[str, str]) -> list[ResolvedItem]:
    if len(entries) == 1 and "/" not in entries[0]["rel_path"]:
        e = entries[0]
        return [ResolvedItem(
            provider=PROVIDER_ID, source_url=url, display_name=e["name"], relative_path=e["rel_path"],
            size=e["size"], direct_url=e["direct_url"], expires_at=expires_at, headers=dict(dl_headers),
            item_id=e["id"], metadata={"type": "file", "mode": "tree", "node": e["id"], "link_uuid": link_uuid},
        )]

    root_id = f"folder:{link_uuid}"
    items: list[ResolvedItem] = [ResolvedItem(
        provider=PROVIDER_ID, source_url=url, display_name=root_name, relative_path=root_name,
        size=None, direct_url=None, expires_at=expires_at, item_id=root_id,
        metadata={"type": "folder", "mode": "tree", "node": root_id, "parent_id": None, "link_uuid": link_uuid},
    )]
    seen: dict[str, str] = {"": root_id}
    for e in entries:
        parts, parent_id, prefix = e["rel_path"].split("/"), root_id, ""
        for part in parts[:-1]:
            prefix = f"{prefix}/{part}".lstrip("/")
            if prefix not in seen:
                fid = f"folder:{link_uuid}:{prefix}"
                seen[prefix] = fid
                items.append(ResolvedItem(
                    provider=PROVIDER_ID, source_url=url, display_name=part,
                    relative_path=f"{root_name}/{prefix}", size=None, direct_url=None,
                    expires_at=expires_at, item_id=fid, parent_id=parent_id,
                    metadata={"type": "folder", "mode": "tree", "node": fid, "parent_id": parent_id, "link_uuid": link_uuid},
                ))
            parent_id = seen[prefix]
        items.append(ResolvedItem(
            provider=PROVIDER_ID, source_url=url, display_name=e["name"],
            relative_path=f"{root_name}/{e['rel_path']}", size=e["size"], direct_url=e["direct_url"],
            expires_at=expires_at, headers=dict(dl_headers), item_id=e["id"], parent_id=parent_id,
            metadata={"type": "file", "mode": "tree", "node": e["id"], "parent_id": parent_id, "link_uuid": link_uuid},
        ))
    return items


def enumerate(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    secrets = dict(secrets or {})
    link_uuid = _parse_link_uuid(url)
    data, dl_headers = _fetch_transfer(link_uuid, url, secrets)
    root_name, expires_at, entries = _extract_entries(link_uuid, data)
    return _build_tree(url, link_uuid, root_name, expires_at, entries, dl_headers)


def resolve(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    secrets = dict(secrets or {})
    selected = _selected_ids(secrets.get("selected_item_ids"))
    if selected is not None and not selected:
        raise NeedsUser("No SwissTransfer files are selected", "file_selection")
    files = [i for i in enumerate(url, secrets) if i.metadata.get("type") == "file"]
    if selected is not None:
        files = [i for i in files if i.item_id in selected]
    if not files:
        raise ProviderUnavailable("SwissTransfer link contains no selected downloadable files")
    return files


def refresh(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    return resolve(url, secrets)

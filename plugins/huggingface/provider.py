"""Hugging Face Hub provider with recursive tree enumeration and direct LFS/CDN URLs."""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from engine import route_http
from engine.errors import NeedsUser, ProviderMappedError, ProviderUnavailable
from engine.models import ResolvedItem

PROVIDER_ID = "huggingface"
_HF_HOSTS = {"huggingface.co", "www.huggingface.co", "hf.co", "www.hf.co"}
_ACTIONS = {"tree", "blob", "resolve", "raw"}
_USER_AGENT = "MossDL/1.0 (+https://huggingface.co)"
_NEXT_LINK_RE = re.compile(r'<([^>]+)>\s*;\s*rel="next"')
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


@dataclass(frozen=True, slots=True)
class ParsedHFUrl:
    repo_type: str      # "models" | "datasets" | "spaces"
    url_prefix: str     # "" | "datasets/" | "spaces/"
    repo_id: str        # "owner/repo" or "repo"
    revision: str       # e.g. "main"
    subpath: str        # repo-relative path without leading/trailing slash
    is_file: bool       # True for /blob/, /resolve/, /raw/


def parse_hf_url(url: str) -> ParsedHFUrl:
    parsed = urllib.parse.urlsplit((url or "").strip())
    host = (parsed.hostname or "").lower()
    if host not in _HF_HOSTS:
        raise ProviderUnavailable(f"Unsupported Hugging Face host: {host or url}")

    parts = [urllib.parse.unquote(p) for p in parsed.path.split("/") if p]
    if not parts:
        raise ProviderUnavailable("Hugging Face URL is missing repository path")

    if parts[0] in ("datasets", "spaces"):
        repo_type = parts[0]
        url_prefix = f"{parts[0]}/"
        rest = parts[1:]
    else:
        repo_type = "models"
        url_prefix = ""
        rest = parts

    if not rest:
        raise ProviderUnavailable("Hugging Face URL is missing repository name")

    # Handle single-segment repos (e.g. /gpt2 or /gpt2/blob/main/config.json)
    if len(rest) == 1:
        return ParsedHFUrl(repo_type, url_prefix, rest[0], "main", "", False)
    if len(rest) >= 3 and rest[1] in _ACTIONS:
        repo_id, action, rev, tail = rest[0], rest[1], rest[2], rest[3:]
    else:
        repo_id = f"{rest[0]}/{rest[1]}"
        if len(rest) == 2:
            return ParsedHFUrl(repo_type, url_prefix, repo_id, "main", "", False)
        action = rest[2]
        if action not in _ACTIONS:
            raise ProviderUnavailable(f"Unsupported Hugging Face URL section: /{action}")
        rev = rest[3] if len(rest) >= 4 else "main"
        tail = rest[4:]

    subpath = "/".join(tail).strip("/")
    is_file = action in ("blob", "resolve", "raw")
    if is_file and not subpath:
        raise ProviderUnavailable("Hugging Face file URL is missing a file path")
    return ParsedHFUrl(repo_type, url_prefix, repo_id, rev, subpath, is_file)


def _extract_token(secrets: dict[str, Any] | None) -> str | None:
    sec = secrets or {}
    token = sec.get("token") or sec.get("hf_token") or os.environ.get("HF_TOKEN")
    return str(token).strip() if token else None


def _request_headers(token: str | None) -> dict[str, str]:
    headers = {"User-Agent": _USER_AGENT, "Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _download_headers(token: str | None) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"} if token else {}


def _build_direct_url(info: ParsedHFUrl, file_path: str) -> str:
    rev_q = urllib.parse.quote(info.revision, safe="")
    path_q = urllib.parse.quote(file_path.lstrip("/"), safe="/")
    return f"https://huggingface.co/{info.url_prefix}{info.repo_id}/resolve/{rev_q}/{path_q}?download=true"


def _build_tree_api_url(info: ParsedHFUrl) -> str:
    rev_q = urllib.parse.quote(info.revision, safe="")
    base = f"https://huggingface.co/api/{info.repo_type}/{info.repo_id}/tree/{rev_q}"
    if info.subpath:
        base = f"{base}/{urllib.parse.quote(info.subpath, safe='/')}"
    return f"{base}?recursive=true"


def _map_http_error(exc: urllib.error.HTTPError, url: str) -> Exception:
    code = getattr(exc, "code", None)
    if code in (401, 403):
        return ProviderMappedError(
            f"Hugging Face repository requires authentication or gated access (HTTP {code})",
            "auth_required",
            status_code=code,
        )
    if code == 404:
        return ProviderMappedError(
            f"Hugging Face resource not found (HTTP 404): {url}",
            "not_found",
            status_code=404,
        )
    if code == 429:
        retry_hdr = exc.headers.get("Retry-After") if exc.headers else None
        retry_after = float(retry_hdr) if retry_hdr and retry_hdr.isdigit() else None
        return ProviderMappedError(
            "Hugging Face rate limit exceeded (HTTP 429)",
            "quota_exceeded",
            status_code=429,
            retry_after=retry_after,
        )
    return ProviderUnavailable(f"Hugging Face HTTP error {code}: {exc.reason}")


def _fetch_tree_entries(api_url: str, headers: dict[str, str]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    next_url: str | None = api_url
    while next_url:
        req = urllib.request.Request(next_url, headers=headers, method="GET")
        try:
            with route_http.urlopen(req, timeout=30) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                link_header = resp.headers.get("Link") or ""
        except urllib.error.HTTPError as exc:
            raise _map_http_error(exc, next_url) from exc
        except urllib.error.URLError as exc:
            raise ProviderUnavailable(f"Hugging Face network error: {exc.reason}") from exc
        except json.JSONDecodeError as exc:
            raise ProviderUnavailable(f"Invalid Hugging Face API JSON: {exc}") from exc

        if not isinstance(payload, list):
            raise ProviderUnavailable("Unexpected Hugging Face tree API payload")
        entries.extend(item for item in payload if isinstance(item, dict))
        match = _NEXT_LINK_RE.search(link_header)
        next_url = match.group(1) if match else None
    return entries


def _probe_file_head(direct_url: str, headers: dict[str, str]) -> tuple[int | None, str | None]:
    req = urllib.request.Request(direct_url, headers=headers, method="HEAD")
    try:
        with route_http.urlopen(req, timeout=30) as resp:
            raw_size = resp.headers.get("X-Linked-Size") or resp.headers.get("Content-Length")
            size = int(raw_size) if raw_size and raw_size.isdigit() else None
            raw_etag = (resp.headers.get("X-Linked-Etag") or resp.headers.get("ETag") or "").strip('"')
            sha256 = raw_etag if _SHA256_RE.match(raw_etag) else None
            return size, sha256
    except urllib.error.HTTPError as exc:
        raise _map_http_error(exc, direct_url) from exc
    except urllib.error.URLError as exc:
        raise ProviderUnavailable(f"Hugging Face network error: {exc.reason}") from exc


def _relative_to_subpath(entry_path: str, subpath: str) -> str:
    clean = entry_path.strip("/")
    if subpath and clean.startswith(f"{subpath}/"):
        return clean[len(subpath) + 1:]
    return clean


def _selected_ids(value: Any) -> set[str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        return {p.strip() for p in value.split(",") if p.strip()}
    if isinstance(value, (list, tuple, set)):
        return {str(p) for p in value if str(p)}
    raise ValueError("selected_item_ids must be an array or comma-separated string")


def _make_folder_item(url: str, info: ParsedHFUrl, rel_path: str) -> ResolvedItem:
    parent_rel, _, name = rel_path.rpartition("/")
    parent_id = f"folder:{parent_rel}" if parent_rel else None
    return ResolvedItem(
        provider=PROVIDER_ID,
        source_url=url,
        display_name=name,
        relative_path=rel_path,
        size=None,
        direct_url=None,
        item_id=f"folder:{rel_path}",
        parent_id=parent_id,
        folder_path=parent_rel,
        metadata={
            "type": "folder",
            "mode": "tree",
            "repo_id": info.repo_id,
            "repo_type": info.repo_type,
            "revision": info.revision,
            "parent_id": parent_id,
        },
    )


def enumerate(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    info = parse_hf_url(url)
    if info.is_file:
        return resolve(url, secrets)

    token = _extract_token(secrets)
    entries = _fetch_tree_entries(_build_tree_api_url(info), _request_headers(token))
    dl_headers = _download_headers(token)

    folders_seen: set[str] = set()
    items: list[ResolvedItem] = []

    def ensure_folders(rel_dir: str) -> None:
        if not rel_dir:
            return
        acc = ""
        for part in rel_dir.split("/"):
            acc = f"{acc}/{part}" if acc else part
            if acc not in folders_seen:
                folders_seen.add(acc)
                items.append(_make_folder_item(url, info, acc))

    for entry in entries:
        entry_path = str(entry.get("path") or "").strip("/")
        if not entry_path:
            continue
        rel_path = _relative_to_subpath(entry_path, info.subpath)
        if entry.get("type") == "directory":
            ensure_folders(rel_path)
            continue

        parent_rel, _, name = rel_path.rpartition("/")
        ensure_folders(parent_rel)
        lfs = entry.get("lfs") if isinstance(entry.get("lfs"), dict) else {}
        size = lfs.get("size") if isinstance(lfs.get("size"), int) else entry.get("size")
        sha256 = str(lfs.get("oid")) if lfs.get("oid") else None
        parent_id = f"folder:{parent_rel}" if parent_rel else None
        meta: dict[str, Any] = {
            "type": "file",
            "mode": "tree",
            "repo_id": info.repo_id,
            "repo_type": info.repo_type,
            "revision": info.revision,
            "path": entry_path,
            "parent_id": parent_id,
        }
        if sha256:
            meta["sha256"] = sha256

        items.append(ResolvedItem(
            provider=PROVIDER_ID,
            source_url=url,
            display_name=name,
            relative_path=rel_path,
            size=int(size) if isinstance(size, int) else None,
            direct_url=_build_direct_url(info, entry_path),
            headers=dict(dl_headers),
            checksum=f"sha256:{sha256}" if sha256 else None,
            item_id=entry_path,
            parent_id=parent_id,
            folder_path=parent_rel,
            metadata=meta,
        ))

    if not items:
        raise ProviderUnavailable(f"Hugging Face repository contains no files: {info.repo_id}")
    return items


def resolve(url: str, secrets: dict[str, Any] | None = None) -> list[ResolvedItem]:
    info = parse_hf_url(url)
    token = _extract_token(secrets)
    if info.is_file:
        direct_url = _build_direct_url(info, info.subpath)
        size, sha256 = _probe_file_head(direct_url, _request_headers(token))
        parent_rel, _, name = info.subpath.rpartition("/")
        meta: dict[str, Any] = {
            "type": "file",
            "repo_id": info.repo_id,
            "repo_type": info.repo_type,
            "revision": info.revision,
            "path": info.subpath,
        }
        if sha256:
            meta["sha256"] = sha256
        return [ResolvedItem(
            provider=PROVIDER_ID,
            source_url=url,
            display_name=name,
            relative_path=info.subpath,
            size=size,
            direct_url=direct_url,
            headers=_download_headers(token),
            checksum=f"sha256:{sha256}" if sha256 else None,
            item_id=info.subpath,
            folder_path=parent_rel,
            metadata=meta,
        )]

    selected = _selected_ids((secrets or {}).get("selected_item_ids"))
    if selected is not None and not selected:
        raise NeedsUser("No Hugging Face files are selected", "file_selection")

    files = [
        item for item in enumerate(url, secrets)
        if item.metadata.get("type") == "file"
        and (selected is None or item.item_id in selected or item.relative_path in selected)
    ]
    if not files:
        raise ProviderUnavailable(f"Hugging Face repository contains no downloadable files: {info.repo_id}")
    return files

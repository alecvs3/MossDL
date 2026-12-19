"""Link Grabber expanders for GitHub Releases, Hugging Face repos/datasets, and safe paths.

Converts official JSON API responses into safe, hierarchical package items with
published SHA-256 digests attached wherever the upstream platform provides them.
"""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from . import route_http

_GITHUB_RELEASE_RE = re.compile(
    r"^https?://(?:www\.)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/releases/(?:tag/([^/?#]+)|(latest))/?$",
    re.I,
)
_HF_REPO_RE = re.compile(
    r"^https?://(?:www\.)?huggingface\.co/(?:(datasets)/)?([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)(?:/tree/([^/?#]+)(?:/(.+?))?)?/?$",
    re.I,
)


@dataclass(frozen=True)
class GrabbedAsset:
    name: str
    relative_path: str
    url: str
    size: int | None = None
    sha256: str | None = None


def _is_safe_rel_path(raw: str) -> bool:
    if not raw or "\x00" in raw:
        return False
    norm = raw.replace("\\", "/")
    if norm.startswith("/") or ":" in norm:
        return False
    return all(part not in {"..", ""} for part in norm.split("/") if part != ".")


def parse_github_release_url(url: str) -> tuple[str, str, str] | None:
    """Return ``(owner, repo, tag_or_latest)`` for a GitHub release page URL."""
    m = _GITHUB_RELEASE_RE.match((url or "").strip())
    if not m:
        return None
    owner, repo, tag, latest = m.groups()
    return owner, repo, (urllib.parse.unquote(tag) if tag else (latest or "latest"))


def parse_huggingface_url(url: str) -> tuple[str, str, str, str, str] | None:
    """Return ``(kind, owner, name, revision, subpath)`` for a Hugging Face URL."""
    m = _HF_REPO_RE.match((url or "").strip())
    if not m:
        return None
    is_dataset, owner, name, rev, subpath = m.groups()
    kind = "datasets" if is_dataset else "models"
    return kind, owner, name, urllib.parse.unquote(rev or "main"), urllib.parse.unquote((subpath or "").strip("/"))


def assets_from_github_release_json(payload: dict[str, Any]) -> tuple[list[GrabbedAsset], int]:
    """Convert GitHub Releases API JSON into verified ``GrabbedAsset`` items."""
    out: list[GrabbedAsset] = []
    skipped = 0
    for asset in payload.get("assets") or []:
        name = str(asset.get("name") or "").strip()
        dl_url = str(asset.get("browser_download_url") or "").strip()
        if not name or not dl_url.startswith(("https://", "http://")) or not _is_safe_rel_path(name):
            skipped += 1
            continue
        size = asset.get("size")
        digest_raw = str(asset.get("digest") or "").strip().lower()
        sha256 = digest_raw[7:] if digest_raw.startswith("sha256:") and len(digest_raw) == 71 else None
        out.append(GrabbedAsset(
            name=name,
            relative_path=name,
            url=dl_url,
            size=int(size) if isinstance(size, int) and size >= 0 else None,
            sha256=sha256,
        ))
    return out, skipped


def assets_from_huggingface_tree_json(
    kind: str, owner: str, repo: str, commit_sha: str, items: list[dict[str, Any]]
) -> tuple[list[GrabbedAsset], int]:
    """Convert Hugging Face `/api/.../tree/<rev>` JSON into commit-pinned assets."""
    prefix = f"datasets/{owner}/{repo}" if kind == "datasets" else f"{owner}/{repo}"
    out: list[GrabbedAsset] = []
    skipped = 0
    for entry in items or []:
        if entry.get("type") != "file":
            continue
        rel = str(entry.get("path") or "").strip()
        if not _is_safe_rel_path(rel):
            skipped += 1
            continue
        lfs = entry.get("lfs") if isinstance(entry.get("lfs"), dict) else None
        sha_raw = str((lfs or {}).get("oid") or "").strip().lower()
        sha256 = sha_raw if len(sha_raw) == 64 and all(c in "0123456789abcdef" for c in sha_raw) else None
        size = (lfs or {}).get("size") if lfs else entry.get("size")
        quoted = "/".join(urllib.parse.quote(part, safe="") for part in rel.split("/"))
        url = f"https://huggingface.co/{prefix}/resolve/{urllib.parse.quote(commit_sha, safe='')}/{quoted}"
        out.append(GrabbedAsset(
            name=rel.rsplit("/", 1)[-1],
            relative_path=rel,
            url=url,
            size=int(size) if isinstance(size, int) and size >= 0 else None,
            sha256=sha256,
        ))
    return out, skipped


def fetch_github_release_assets(url: str, *, timeout: float = 15.0) -> tuple[list[GrabbedAsset], int]:
    parsed = parse_github_release_url(url)
    if not parsed:
        raise ValueError("not a GitHub release URL")
    owner, repo, ref = parsed
    api = (
        f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
        if ref == "latest"
        else f"https://api.github.com/repos/{owner}/{repo}/releases/tags/{urllib.parse.quote(ref, safe='')}"
    )
    req = urllib.request.Request(api, headers={"Accept": "application/vnd.github+json", "User-Agent": "MossDL"})
    with route_http.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return assets_from_github_release_json(data)

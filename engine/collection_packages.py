"""Canonical collection package identity, classification, and helpers.

Collections (albums, playlists, TV/anime series, manga/book chapters, image
galleries, RSS/podcast feeds, and cloud/open-dir folders) share the collapsible
package UI with multipart archives while staying completely decoupled from
multipart archive orchestration (no Part-1 leader hold, no atomic preflight
rendezvous, and no archive-joiner coupling).
"""
from __future__ import annotations

import hashlib
import re
from typing import Any
from urllib.parse import urlsplit

COLLECTION_PREFIX = "collection:"

COLLECTION_SUBTYPES: frozenset[str] = frozenset({
    "album",
    "playlist",
    "series",
    "gallery",
    "folder",
    "feed",
    "collection",
})

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9]+")


def normalize_collection_subtype(raw: str | None) -> str:
    value = str(raw or "").strip().lower()
    return value if value in COLLECTION_SUBTYPES else "collection"


def is_collection_package(task_or_key: Any) -> bool:
    """Return True if a task, dict, or package_key represents a collection package."""
    if task_or_key is None:
        return False
    if isinstance(task_or_key, str):
        return task_or_key.strip().lower().startswith(COLLECTION_PREFIX)
    if isinstance(task_or_key, dict):
        pkey = str(task_or_key.get("package_key") or "").strip().lower()
        if pkey.startswith(COLLECTION_PREFIX):
            return True
        bc = task_or_key.get("browser_context")
        if isinstance(bc, dict) and str(bc.get("package_kind") or "").lower() == "collection":
            return True
        return str(task_or_key.get("package_kind") or "").lower() == "collection"
    pkey = str(getattr(task_or_key, "package_key", None) or "").strip().lower()
    if pkey.startswith(COLLECTION_PREFIX):
        return True
    bc = getattr(task_or_key, "browser_context", None)
    if isinstance(bc, dict) and str(bc.get("package_kind") or "").lower() == "collection":
        return True
    return False


def _normalize_origin_scope(origin: str) -> str:
    raw = str(origin or "").strip()
    if not raw:
        return ""
    if "://" in raw:
        parsed = urlsplit(raw)
        host = (parsed.hostname or "").lower().removeprefix("www.")
        path = (parsed.path or "/").rstrip("/") or "/"
        return f"{host}{path.lower()}"
    return raw.lower().removeprefix("www.")


def make_collection_key(
    title: str,
    *,
    subtype: str = "collection",
    origin: str = "",
    artist: str = "",
) -> str:
    """Build a collision-safe, deterministic ``collection:`` package key.

    Format: ``collection:<subtype>:<8-hex-scope-hash>:<slug>``
    Same (subtype, origin/artist, title) always produces the same key so
    incremental downloads from the same album/series/folder merge cleanly,
    while identically named collections from different artists or sites stay
    distinct.
    """
    norm_subtype = normalize_collection_subtype(subtype)
    clean_title = re.sub(r"\s+", " ", str(title or "").strip())
    norm_title = clean_title.lower() or "collection"
    norm_artist = re.sub(r"\s+", " ", str(artist or "").strip()).lower()
    norm_origin = _normalize_origin_scope(origin)
    scope_material = f"{norm_subtype}\0{norm_artist}\0{norm_origin}\0{norm_title}"
    scope_hash = hashlib.sha256(scope_material.encode("utf-8")).hexdigest()[:8]
    slug = _SLUG_CLEAN_RE.sub("-", norm_title).strip("-")[:48] or "collection"
    return f"{COLLECTION_PREFIX}{norm_subtype}:{scope_hash}:{slug}"


def parse_collection_key(raw_key: str) -> tuple[str, str] | None:
    """Parse both canonical and legacy ``collection:`` keys into (subtype, fallback_title)."""
    key = str(raw_key or "").strip()
    if not key.lower().startswith(COLLECTION_PREFIX):
        return None
    body = key[len(COLLECTION_PREFIX):]
    parts = body.split(":", 2)
    if (
        len(parts) == 3
        and parts[0].lower() in COLLECTION_SUBTYPES
        and len(parts[1]) == 8
        and all(ch in "0123456789abcdef" for ch in parts[1].lower())
    ):
        subtype = parts[0].lower()
        slug_title = parts[2].replace("-", " ").strip() or "Collection"
        return subtype, slug_title
    if "::" in body:
        artist, album = body.split("::", 1)
        artist_clean, album_clean = artist.strip(), album.strip()
        if artist_clean and album_clean:
            return "album", f"{artist_clean} — {album_clean}"
        return "album", album_clean or artist_clean or "Album"
    return "collection", body.replace("-", " ").replace("_", " ").strip() or "Collection"

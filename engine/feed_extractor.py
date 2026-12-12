"""RSS / Atom / Podcast / Sitemap XML feed extractor (strictly XML-gated).

Never runs on HTML pages. Uses `feedparser` (lazy-loaded) for RSS/Atom/Podcast
feeds and stdlib `xml.etree.ElementTree` for XML sitemaps.
"""
from __future__ import annotations

import logging
import re
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any

from .media_classifier import sanitize_segment
from .models import ResolvedItem

logger = logging.getLogger(__name__)

XML_CONTENT_TYPES = frozenset({
    "application/rss+xml",
    "application/atom+xml",
    "application/xml",
    "text/xml",
    "application/rdf+xml",
})

_FEED_PREFIX_RE = re.compile(rb"^\s*(?:<\?xml[^>]*\?>\s*)?(?:<!--.*?-->\s*)*<(?:rss|feed|rdf:RDF|urlset|sitemapindex)\b", re.I | re.S)


def is_xml_feed_response(content_type: str | None, body_prefix: bytes) -> bool:
    """Return True only when headers or byte prefix clearly indicate an XML feed/sitemap."""
    ct = (content_type or "").split(";", 1)[0].strip().lower()
    if ct in {"text/html", "application/xhtml+xml"}:
        return False
    if ct in XML_CONTENT_TYPES:
        return bool(_FEED_PREFIX_RE.search(body_prefix[:4096]))
    return bool(_FEED_PREFIX_RE.search(body_prefix[:4096]))


def _parse_duration_seconds(raw: Any) -> int | None:
    if isinstance(raw, (int, float)) and raw > 0:
        return int(raw)
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if s.isdigit():
        return int(s)
    parts = s.split(":")
    if len(parts) in (2, 3) and all(p.isdigit() for p in parts):
        nums = [int(p) for p in parts]
        if len(nums) == 2:
            return nums[0] * 60 + nums[1]
        return nums[0] * 3600 + nums[1] * 60 + nums[2]
    return None


def _parse_sitemap(xml_bytes: bytes, source_url: str, max_items: int = 500) -> dict[str, Any] | None:
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return None
    tag_name = root.tag.rsplit("}", 1)[-1].lower()
    if tag_name not in {"urlset", "sitemapindex"}:
        return None

    urls: list[str] = []
    for elem in root.iter():
        if elem.tag.rsplit("}", 1)[-1].lower() == "loc" and elem.text:
            loc = elem.text.strip()
            if loc.startswith(("http://", "https://")):
                urls.append(loc)
                if len(urls) >= max_items:
                    break
    if not urls:
        return None

    host = urllib.parse.urlsplit(source_url).hostname or "sitemap"
    root_id = "sitemap-root"
    tree_items: list[dict[str, Any]] = [{
        "item_id": root_id,
        "display_name": f"{host} (Sitemap)",
        "relative_path": host,
        "size": None,
        "metadata": {"type": "folder", "node": root_id, "extractor": "sitemap"},
    }]
    resolved: list[ResolvedItem] = []
    for idx, loc in enumerate(urls, start=1):
        leaf = urllib.parse.unquote(urllib.parse.urlsplit(loc).path.rstrip("/").rsplit("/", 1)[-1] or f"item-{idx}")
        item_id = f"sitemap-{idx}"
        tree_items.append({
            "item_id": item_id,
            "display_name": leaf,
            "relative_path": f"{host}/{leaf}",
            "size": None,
            "source_url": loc,
            "track_number": idx,
            "metadata": {"type": "file", "node": item_id, "parent_id": root_id, "source_url": loc},
        })
        resolved.append(ResolvedItem(
            provider="feed", source_url=source_url, display_name=leaf, direct_url=loc,
            relative_path=host, item_id=item_id, metadata={"extractor": "sitemap"},
        ))
    return {
        "kind": "sitemap",
        "source_url": source_url,
        "title": f"{host} Sitemap",
        "count": len(resolved),
        "tree_items": tree_items,
        "resolved_items": resolved,
    }


def parse_feed_bytes(xml_bytes: bytes, source_url: str, *, max_items: int = 200) -> dict[str, Any] | None:
    """Parse RSS, Atom, Podcast, or Sitemap XML bytes into tree_items + ResolvedItems."""
    if not xml_bytes:
        return None
    if re.search(rb"<(?:urlset|sitemapindex)\b", xml_bytes[:4096], re.I):
        return _parse_sitemap(xml_bytes, source_url, max_items=max_items)

    try:
        import feedparser
    except ImportError:
        logger.warning("[FEED_EXTRACTOR] feedparser unavailable")
        return None

    parsed = feedparser.parse(xml_bytes)
    entries = list(parsed.get("entries") or [])
    if not entries:
        return None

    feed_meta = parsed.get("feed") or {}
    show_title = str(feed_meta.get("title") or urllib.parse.urlsplit(source_url).hostname or "Feed").strip()
    show_author = str(feed_meta.get("author") or feed_meta.get("itunes_author") or "").strip()
    show_image = ""
    if isinstance(feed_meta.get("image"), dict):
        show_image = str(feed_meta["image"].get("href") or feed_meta["image"].get("url") or "")

    subfolder = sanitize_segment(show_title, fallback="Feed")
    root_id = "feed-root"
    tree_items: list[dict[str, Any]] = [{
        "item_id": root_id,
        "display_name": show_title,
        "relative_path": subfolder,
        "size": None,
        "metadata": {"type": "folder", "node": root_id, "extractor": "rss", "album": show_title, "artist": show_author},
    }]
    resolved: list[ResolvedItem] = []

    for idx, entry in enumerate(entries[:max_items], start=1):
        ep_title = str(entry.get("title") or f"Episode {idx}").strip()
        enclosures = list(entry.get("enclosures") or [])
        media_contents = list(entry.get("media_content") or [])
        target_url = ""
        mime = ""
        size: int | None = None
        if enclosures:
            enc = enclosures[0]
            target_url = str(enc.get("href") or enc.get("url") or "")
            mime = str(enc.get("type") or "")
            try:
                raw_len = int(enc.get("length") or 0)
                if raw_len > 0:
                    size = raw_len
            except (TypeError, ValueError):
                pass
        elif media_contents:
            mc = media_contents[0]
            target_url = str(mc.get("url") or "")
            mime = str(mc.get("type") or "")
        else:
            target_url = str(entry.get("link") or "")

        if not target_url.startswith(("http://", "https://")):
            continue

        ext = ""
        leaf = urllib.parse.urlsplit(target_url).path.rsplit("/", 1)[-1]
        if "." in leaf:
            ext = leaf.rsplit(".", 1)[-1].lower()[:6]
        elif "mpeg" in mime or "mp3" in mime:
            ext = "mp3"
        elif "mp4" in mime or "m4a" in mime:
            ext = "m4a"
        elif "ogg" in mime:
            ext = "ogg"

        clean_name = sanitize_segment(ep_title, fallback=f"episode_{idx:02d}")
        display_name = f"{clean_name}.{ext}" if (ext and not clean_name.lower().endswith(f".{ext}")) else clean_name
        duration = _parse_duration_seconds(entry.get("itunes_duration"))
        ep_thumb = show_image
        if isinstance(entry.get("image"), dict):
            ep_thumb = str(entry["image"].get("href") or ep_thumb)

        item_id = f"feed-{idx}"
        is_podcast = mime.startswith(("audio/", "video/")) or ext in {"mp3", "m4a", "ogg", "opus", "mp4"}
        tree_items.append({
            "item_id": item_id,
            "display_name": ep_title,
            "relative_path": f"{subfolder}/{display_name}",
            "size": size,
            "source_url": target_url,
            "duration": duration,
            "track_number": idx,
            "quality_badge": ext.upper() if ext else None,
            "thumbnail": ep_thumb or None,
            "metadata": {
                "type": "file",
                "node": item_id,
                "parent_id": root_id,
                "source_url": target_url,
                "direct_url": target_url,
                "album": show_title,
                "album_artist": show_author,
                "artist": show_author,
                "track_number": idx,
                "track_total": min(len(entries), max_items),
                "source_kind": "podcast" if is_podcast else "feed",
                "thumbnail": ep_thumb,
            },
        })
        resolved.append(ResolvedItem(
            provider="feed",
            source_url=source_url,
            display_name=display_name,
            direct_url=target_url,
            size=size,
            relative_path=subfolder,
            item_id=item_id,
            metadata={
                "title": ep_title,
                "album": show_title,
                "artist": show_author,
                "track_number": idx,
                "duration": duration,
                "thumbnail": ep_thumb,
                "source_kind": "podcast" if is_podcast else "feed",
            },
        ))

    if not resolved:
        return None
    return {
        "kind": "podcast" if any((r.metadata or {}).get("source_kind") == "podcast" for r in resolved) else "feed",
        "source_url": source_url,
        "title": show_title,
        "artist": show_author,
        "thumbnail": show_image or None,
        "count": len(resolved),
        "tree_items": tree_items,
        "resolved_items": resolved,
    }

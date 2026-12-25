"""In-process image & gallery extractor powered by gallery-dl (lazy-loaded).

Enumerates direct image/media URLs from 350+ gallery, booru, art, and social
sites without downloading payloads, returning both `ProviderTreeItem` lists
for the unified tree picker and `ResolvedItem` objects for `transfer-core`.
"""
from __future__ import annotations

import importlib.util
import logging
import re
import urllib.parse
from typing import Any

from . import route_http
from .extractor_index import lookup_url
from .media_classifier import sanitize_segment
from .models import ResolvedItem

logger = logging.getLogger(__name__)

_HAS_GALLERYDL = importlib.util.find_spec("gallery_dl") is not None


def _extract_author(kw: dict[str, Any]) -> str:
    for key in ("artist", "author", "user", "username", "uploader", "account"):
        val = kw.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
        if isinstance(val, dict):
            for sub in ("name", "username", "acct", "nick", "display_name"):
                sval = val.get(sub)
                if isinstance(sval, str) and sval.strip():
                    return sval.strip()
    return ""


def _extract_date_str(kw: dict[str, Any]) -> str:
    val = kw.get("date")
    if hasattr(val, "year") and hasattr(val, "month") and hasattr(val, "day"):
        try:
            if int(val.year) >= 1990:
                return f"{int(val.year):04d}-{int(val.month):02d}-{int(val.day):02d}"
        except Exception:
            pass
    return ""


def _build_gallery_filename(
    kw: dict[str, Any],
    *,
    category: str,
    author: str,
    title: str,
    idx: int,
    ext: str,
) -> str:
    post_id = str(
        kw.get("tweet_id") or kw.get("post_id") or kw.get("submission_id") or kw.get("id") or ""
    ).strip()
    date_str = _extract_date_str(kw)
    num = kw.get("num") if isinstance(kw.get("num"), int) else idx
    total = kw.get("count") if isinstance(kw.get("count"), int) else None
    raw_fname = str(kw.get("filename") or "").strip()

    if title:
        # Strip MediaWiki "File:" prefix and any trailing file extension already in title
        clean_title = re.sub(r"^(?:File|Image)\s*:\s*", "", title, flags=re.I).strip()
        if ext and clean_title.lower().endswith(f".{ext}"):
            clean_title = clean_title[: -(len(ext) + 1)].strip()
        elif re.search(r"\.(?:jpg|jpeg|png|webp|gif|avif|svg|tiff|mp4|webm)$", clean_title, re.I):
            clean_title = clean_title.rsplit(".", 1)[0].strip()
        title = clean_title

    if author and title and title.lower() != author.lower():
        stem = f"{author} - {title}" + (f" ({num})" if (total and total > 1) else "")
    elif author and post_id:
        parts = [author]
        if date_str:
            parts.append(date_str)
        parts.append(post_id)
        if (total and total > 1) or (num and num > 1):
            parts.append(str(num))
        stem = "_".join(parts)
    elif title:
        stem = title + (f" ({num})" if (total and total > 1) or idx > 1 else "")
    elif raw_fname:
        stem = raw_fname
    else:
        stem = f"{category}_{idx:03d}"

    fname = sanitize_segment(stem, fallback=f"item_{idx:03d}")
    if ext and not fname.lower().endswith(f".{ext}"):
        fname = f"{fname}.{ext}"
    return fname


class GalleryExtractor:
    """Lazy wrapper around gallery-dl for metadata + URL enumeration."""

    def __init__(self, max_items: int = 200) -> None:
        self.available = _HAS_GALLERYDL
        self.max_items = max_items
        self.last_error: str | None = None

    def can_handle(self, url: str) -> bool:
        if not self.available or not url:
            return False
        lookup = lookup_url(url)
        if not lookup["gallerydl"]:
            return False
        return True

    @staticmethod
    def _use_login(extr: Any, url: str, cookies: dict[str, str] | None, browser: str | None) -> None:
        """Load the person's login into gallery-dl, limited to the extractor's own cookie domain."""
        domain = str(getattr(extr, "cookies_domain", None) or "")
        base_init = getattr(extr, "_init_cookies", None)
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        bare = domain.lstrip(".").lower()
        if not bare or base_init is None or not (host == bare or host.endswith("." + bare)):
            logger.info("[GALLERY_DL] login cookies not used for %s: no matching cookie domain", host)
            return

        # Extractors derive tokens from the jar in _init(), so cookies must be there before it runs.
        def init_cookies() -> None:
            base_init()
            if browser:
                try:
                    from gallery_dl.cookies import load_cookies
                    for cookie in load_cookies([browser, None, None, None, domain]):
                        extr.cookies.set_cookie(cookie)
                except Exception as exc:
                    logger.warning("[GALLERY_DL] could not read %s cookies for %s: %s", browser, bare, exc)
            if cookies:
                extr.cookies_update_dict(cookies, domain)

        extr._init_cookies = init_cookies

    def enumerate(
        self,
        url: str,
        *,
        max_items: int | None = None,
        cookies: dict[str, str] | None = None,
        browser: str | None = None,
        _depth: int = 0,
    ) -> dict[str, Any] | None:
        """Enumerate gallery items via gallery-dl without downloading any files."""
        if not self.available or not url:
            return None
        if _depth == 0:
            self.last_error = None
        cap = max_items or self.max_items
        try:
            from gallery_dl import extractor as gdl_extractor
            from gallery_dl.extractor.message import Message
        except ImportError:
            logger.info("[GALLERY_DL] gallery_dl unavailable for %s", url)
            return None

        extr = gdl_extractor.find(url)
        if extr is None:
            logger.info("[GALLERY_DL] no extractor matched %s", url)
            return None

        # Raises when the selected route is unusable. The instance override keeps
        # concurrent galleries on different routes apart.
        proxy = route_http.active_proxy()
        configured = extr.config
        extr.config = lambda key, default=None: (
            proxy if key == "proxy" else False if key == "proxy-env" else configured(key, default))
        if cookies or browser:
            self._use_login(extr, url, cookies, browser)
        extr.initialize()
        category = str(getattr(extr, "category", "") or "gallery")
        headers: dict[str, str] = {}
        for k, v in (getattr(extr, "headers", None) or {}).items():
            if v is not None and str(v).strip() and str(v) != "None":
                headers[str(k)] = str(v)
        session = getattr(extr, "session", None)
        if session is not None and getattr(session, "headers", None):
            for k, v in session.headers.items():
                if v is not None and str(v).strip() and str(v) != "None":
                    headers.setdefault(str(k), str(v))
        headers.setdefault("Referer", url)
        # Wikimedia Foundation's robot policy returns HTTP 429 to generic Mozilla/5.0 UAs
        # on upload.wikimedia.org and requires an identifying client User-Agent.
        if category == "wikimedia" or "wikimedia.org" in url.lower():
            headers["User-Agent"] = "MossDL/0.3 (+https://github.com/alecvs3/MossDL)"

        gallery_title = ""
        gallery_artist = ""
        resolved_items: list[ResolvedItem] = []
        tree_items: list[dict[str, Any]] = []
        queued_urls: list[str] = []

        root_id = "gallery-root"
        idx = 0
        try:
            for msg in extr:
                if not isinstance(msg, tuple) or not msg:
                    continue
                kind = msg[0]
                if kind == Message.Directory:
                    kw = msg[1] if len(msg) > 1 and isinstance(msg[1], dict) else {}
                    gallery_title = gallery_title or str(
                        kw.get("title") or kw.get("album") or kw.get("gallery_title") or kw.get("subreddit") or ""
                    ).strip()
                    gallery_artist = gallery_artist or _extract_author(kw)
                elif kind == Message.Queue:
                    if len(msg) > 1 and isinstance(msg[1], str) and msg[1].startswith(("http://", "https://")):
                        if len(queued_urls) < 5:
                            queued_urls.append(msg[1])
                elif kind == Message.Url:
                    if idx >= cap:
                        break
                    asset_url = str(msg[1] or "").strip()
                    kw = msg[2] if len(msg) > 2 and isinstance(msg[2], dict) else {}
                    if not asset_url.startswith(("http://", "https://")):
                        continue
                    idx += 1
                    item_artist = _extract_author(kw) or gallery_artist
                    if item_artist and not gallery_artist:
                        gallery_artist = item_artist
                    item_title = str(kw.get("title") or gallery_title or "").strip()
                    ext = str(kw.get("extension") or "").lstrip(".").lower()
                    if not ext:
                        params = urllib.parse.parse_qs(urllib.parse.urlsplit(asset_url).query)
                        for fk in ("format", "fm", "ext"):
                            if fk in params and params[fk]:
                                ext = params[fk][0].strip().lstrip(".").lower()[:8]
                                break
                    if not ext:
                        leaf = urllib.parse.urlsplit(asset_url).path.rsplit("/", 1)[-1]
                        if "." in leaf:
                            ext = leaf.rsplit(".", 1)[-1].lower()[:8]
                    if ext == "jpeg":
                        ext = "jpg"
                    fname = _build_gallery_filename(
                        kw,
                        category=category,
                        author=item_artist,
                        title=item_title,
                        idx=idx,
                        ext=ext,
                    )

                    item_id = f"gdl-{idx}"
                    subfolder = sanitize_segment(gallery_title or gallery_artist or category, fallback=category)
                    item_headers = dict(headers)
                    if isinstance(kw.get("_http_headers"), dict):
                        item_headers.update({str(k): str(v) for k, v in kw["_http_headers"].items()})

                    resolved_items.append(
                        ResolvedItem(
                            provider="gallery",
                            source_url=url,
                            display_name=fname,
                            direct_url=asset_url,
                            relative_path=subfolder,
                            headers=item_headers,
                            item_id=item_id,
                            metadata={
                                "extractor": category,
                                "title": gallery_title or fname,
                                "artist": gallery_artist,
                                "track_number": idx,
                                "source_url": asset_url,
                            },
                        )
                    )
                    tree_items.append({
                        "item_id": item_id,
                        "display_name": fname,
                        "relative_path": f"{subfolder}/{fname}",
                        "size": None,
                        "source_url": asset_url,
                        "track_number": idx,
                        "quality_badge": ext.upper() if ext else None,
                        "metadata": {
                            "type": "file",
                            "node": item_id,
                            "parent_id": root_id,
                            "source_url": asset_url,
                            "direct_url": asset_url,
                            "headers": item_headers,
                            "extractor": category,
                        },
                    })
        except Exception as exc:
            self.last_error = str(exc).strip()
            logger.warning("[GALLERY_DL] enumeration stopped early for %s after %d items: %s", url, idx, exc)

        # Follow Message.Queue child URLs (used by Bluesky profiles, Pixiv/ArtStation
        # user pages, etc.) when the parent extractor only delegates to sub-extractors.
        if not resolved_items and queued_urls and _depth < 2:
            for child_url in queued_urls:
                same_host = urllib.parse.urlsplit(child_url).hostname == urllib.parse.urlsplit(url).hostname
                sub = self.enumerate(child_url, max_items=cap - len(resolved_items), browser=browser,
                                     cookies=cookies if same_host else None, _depth=_depth + 1)
                if sub and sub.get("resolved_items"):
                    return sub

        if not resolved_items:
            logger.info("[GALLERY_DL] extractor %s returned 0 assets for %s", category, url)
            return None

        root_label = gallery_title or gallery_artist or urllib.parse.urlsplit(url).hostname or "Gallery"
        full_tree = [
            {
                "item_id": root_id,
                "display_name": root_label,
                "relative_path": root_label,
                "size": None,
                "metadata": {"type": "folder", "node": root_id, "extractor": category},
            },
            *tree_items,
        ]
        return {
            "source_url": url,
            "title": root_label,
            "artist": gallery_artist,
            "extractor": category,
            "count": len(resolved_items),
            "tree_items": full_tree,
            "resolved_items": resolved_items,
        }

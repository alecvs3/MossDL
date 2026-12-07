"""Fast (~150-300ms) oEmbed preview fetcher for popular yt-dlp media sites.

Fetches title, author, optional description/duration, and a route-safe
base64 thumbnail data URL so the Add Download dialog renders a rich video
card immediately while yt-dlp hydrates exact stream qualities in the background.
"""

from __future__ import annotations

import base64
import json
import urllib.parse
import urllib.request
from typing import Any

from . import route_http

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# (host_suffixes, oembed_endpoint_template, provider_label)
_OEMBED_ENDPOINTS: tuple[tuple[tuple[str, ...], str, str], ...] = (
    (("youtube.com", "youtu.be", "youtube-nocookie.com"), "https://www.youtube.com/oembed?url={url}&format=json", "YouTube"),
    (("vimeo.com",), "https://vimeo.com/api/oembed.json?url={url}", "Vimeo"),
    (("soundcloud.com",), "https://soundcloud.com/oembed?format=json&url={url}", "SoundCloud"),
    (("reddit.com", "redd.it"), "https://www.reddit.com/oembed?url={url}", "Reddit"),
    (("ted.com",), "https://www.ted.com/services/v1/oembed.json?url={url}", "TED"),
    (("dailymotion.com", "dai.ly"), "https://www.dailymotion.com/services/oembed?url={url}&format=json", "Dailymotion"),
    (("mixcloud.com",), "https://www.mixcloud.com/oembed/?url={url}&format=json", "Mixcloud"),
    (("loom.com",), "https://www.loom.com/v1/oembed?url={url}", "Loom"),
    (("tiktok.com",), "https://www.tiktok.com/oembed?url={url}", "TikTok"),
)

_MAX_THUMB_BYTES = 512 * 1024


def _match_oembed(url: str) -> tuple[str, str] | None:
    host = (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.").removeprefix("m.").removeprefix("music.")
    if not host:
        return None
    for suffixes, template, label in _OEMBED_ENDPOINTS:
        if any(host == s or host.endswith("." + s) for s in suffixes):
            return template.format(url=urllib.parse.quote(url, safe="")), label
    return None


def _fetch_thumbnail_data_url(thumb_url: str, timeout: float = 3.0) -> str | None:
    if not thumb_url or not thumb_url.startswith(("http://", "https://")):
        return None
    try:
        req = urllib.request.Request(thumb_url, headers={"User-Agent": _UA})
        with route_http.urlopen(req, timeout=timeout) as resp:
            ctype = (resp.headers.get("Content-Type") or "image/jpeg").split(";", 1)[0].strip().lower()
            if not ctype.startswith("image/"):
                return None
            raw = resp.read(_MAX_THUMB_BYTES + 1)
            if not raw or len(raw) > _MAX_THUMB_BYTES:
                return None
            b64 = base64.b64encode(raw).decode("ascii")
            return f"data:{ctype};base64,{b64}"
    except Exception:
        return None


def fetch_media_preview(url: str, timeout: float = 4.0) -> dict[str, Any] | None:
    """Return fast oEmbed preview metadata + route-safe thumbnail data URL, or None."""
    matched = _match_oembed(url)
    if not matched:
        return None
    endpoint, fallback_provider = matched
    try:
        req = urllib.request.Request(endpoint, headers={"User-Agent": _UA, "Accept": "application/json"})
        with route_http.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read(256 * 1024).decode("utf-8", errors="replace"))
        if not isinstance(data, dict):
            return None
        title = str(data.get("title") or "").strip()
        if not title:
            return None
        author = str(data.get("author_name") or "").strip()
        provider = str(data.get("provider_name") or fallback_provider).strip()
        description = str(data.get("description") or "").strip()
        if len(description) > 180:
            description = description[:177].rstrip() + "…"
        duration = data.get("duration")
        thumb_url = str(data.get("thumbnail_url") or "").strip()
        thumb_data = _fetch_thumbnail_data_url(thumb_url) if thumb_url else None
        return {
            "url": url,
            "title": title,
            "author": author,
            "provider_name": provider,
            "description": description or None,
            "duration": int(duration) if isinstance(duration, (int, float)) and duration > 0 else None,
            "thumbnail_data_url": thumb_data,
        }
    except Exception:
        return None

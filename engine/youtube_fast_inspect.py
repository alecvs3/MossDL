"""Fast (~500-800ms) single-GET YouTube video format inspector via ytInitialPlayerResponse.

Avoids yt-dlp's 5-6s multi-client + HLS + Node EJS startup overhead when the UI
only needs title, thumbnail, duration, subtitles, and available video heights.
Falls back cleanly to yt-dlp for playlists, age-gated/members-only videos, or
any non-OK playability status.
"""

from __future__ import annotations

import json
import re
import urllib.parse
from typing import Any

from . import route_http

_YT_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtu.be",
}
_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_PLAYER_MARKER_RE = re.compile(r"var\s+ytInitialPlayerResponse\s*=\s*\{")


def extract_youtube_video_id(url: str, *, allow_playlist: bool = False) -> str | None:
    """Return the 11-char video ID for single-video YouTube URLs, else None."""
    try:
        parsed = urllib.parse.urlsplit(url.strip())
    except Exception:
        return None
    host = (parsed.hostname or "").lower()
    if host not in _YT_HOSTS:
        return None
    qs = urllib.parse.parse_qs(parsed.query)
    if allow_playlist and qs.get("list"):
        return None
    if host.endswith("youtu.be"):
        vid = parsed.path.lstrip("/").split("/", 1)[0]
        return vid if _VIDEO_ID_RE.match(vid) else None
    if parsed.path == "/watch":
        vid = (qs.get("v") or [""])[0]
        return vid if _VIDEO_ID_RE.match(vid) else None
    if parsed.path.startswith("/shorts/"):
        vid = parsed.path[len("/shorts/"):].split("/", 1)[0]
        return vid if _VIDEO_ID_RE.match(vid) else None
    return None


def _extract_player_response(html_text: str) -> dict[str, Any] | None:
    match = _PLAYER_MARKER_RE.search(html_text)
    if not match:
        return None
    start = match.end() - 1
    try:
        obj, _ = json.JSONDecoder().raw_decode(html_text, start)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def hydrate_youtube_watch_fast(
    url: str,
    *,
    media_options: dict[str, Any] | None = None,
    cookies: dict[str, str] | None = None,
    user_agent: str | None = None,
    timeout: float = 4.5,
) -> dict[str, Any] | None:
    """Return a MediaInspection payload in ~500-800ms via a single watch-page GET."""
    allow_playlist = bool(media_options and media_options.get("mediaPlaylist") == "all")
    vid = extract_youtube_video_id(url, allow_playlist=allow_playlist)
    if not vid:
        return None
    try:
        from curl_cffi import requests as cffi_requests
    except Exception:
        return None

    proxy = route_http.active_proxy() or None
    proxies = {"http": proxy, "https": proxy} if proxy else None
    headers = {"Accept-Language": "en-US,en;q=0.9"}
    if user_agent:
        headers["User-Agent"] = user_agent

    watch_url = f"https://www.youtube.com/watch?v={vid}"
    try:
        resp = cffi_requests.get(
            watch_url,
            impersonate="chrome",
            timeout=timeout,
            headers=headers,
            cookies=cookies or None,
            proxies=proxies,
        )
        if resp.status_code != 200 or not resp.text:
            return None
    except Exception:
        return None

    data = _extract_player_response(resp.text)
    if not data:
        return None
    status = str(((data.get("playabilityStatus") or {}).get("status")) or "").upper()
    if status != "OK":
        return None

    sd = data.get("streamingData") or {}
    raw_formats = list(sd.get("formats") or []) + list(sd.get("adaptiveFormats") or [])
    if not raw_formats:
        return None

    heights = sorted(
        {
            int(f["height"])
            for f in raw_formats
            if isinstance(f, dict)
            and f.get("height")
            and "video" in str(f.get("mimeType") or "").lower()
        },
        reverse=True,
    )
    if not heights:
        return None

    vd = data.get("videoDetails") or {}
    thumbs = ((vd.get("thumbnail") or {}).get("thumbnails")) or []
    best_thumb = None
    for t in reversed(thumbs):
        if isinstance(t, dict) and isinstance(t.get("url"), str) and t["url"].startswith(("http://", "https://")):
            best_thumb = t["url"]
            break

    desc = str(vd.get("shortDescription") or "").strip()
    if len(desc) > 180:
        desc = desc[:177].rstrip() + "…"
    try:
        duration = int(vd["lengthSeconds"]) if vd.get("lengthSeconds") is not None else None
    except (TypeError, ValueError):
        duration = None

    captions = ((data.get("captions") or {}).get("playerCaptionsTracklistRenderer") or {}).get("captionTracks")
    return {
        "title": str(vd.get("title") or "Video").strip() or "Video",
        "uploader": str(vd.get("author") or "").strip(),
        "description": desc or None,
        "duration": duration,
        "thumbnail": best_thumb,
        "extractor": "youtube",
        "is_playlist": False,
        "is_audio_collection": False,
        "playlist_count": 1,
        "entries": [],
        "tree_items": [],
        "available_heights": heights,
        "has_subtitles": bool(captions),
        "format_count": len(raw_formats),
    }

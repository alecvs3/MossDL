"""Fast (<1.5s) playlist/album metadata hydrators for SoundCloud, Bandcamp, and generic yt-dlp sets.

Solves two real-world yt-dlp flat-extraction gaps without slow sequential
`extract_flat=False` loops (12-23s):
  1. SoundCloud sets return URL slugs for tracks 1-5 and bare numeric IDs for tracks 6+;
     one batch `/tracks?ids=...` API v2 call resolves all titles, durations, artwork, and DRM flags in ~400ms.
  2. Bandcamp albums return 24+ tracks in a single `data-tralbum` HTML JSON blob (~1.5s vs 23s).
"""

from __future__ import annotations

import html as _html
import json
import re
import threading
import time
import urllib.parse
import urllib.request
from typing import Any

from . import route_http

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_SC_CLIENT_ID_CACHE: str | None = None
_TRALBUM_RE = re.compile(r'data-tralbum="([^"]+)"', re.I)
_SOLVED_HTML_LOCK = threading.Lock()
_SOLVED_HTML_CACHE: dict[str, tuple[float, str]] = {}
_SOLVED_HTML_TTL_SECS = 180.0


def _norm_html_key(url: str) -> str:
    return url.strip().rstrip("/")


def cache_solved_html(url: str, html_text: str) -> None:
    """Cache browser-solved page HTML briefly so hydrators skip redundant re-fetches."""
    if not url or not html_text or len(html_text) < 200:
        return
    key = _norm_html_key(url)
    now = time.monotonic()
    with _SOLVED_HTML_LOCK:
        if len(_SOLVED_HTML_CACHE) >= 16:
            oldest = min(_SOLVED_HTML_CACHE, key=lambda k: _SOLVED_HTML_CACHE[k][0])
            _SOLVED_HTML_CACHE.pop(oldest, None)
        _SOLVED_HTML_CACHE[key] = (now, html_text)


def get_cached_solved_html(url: str) -> str | None:
    if not url:
        return None
    key = _norm_html_key(url)
    now = time.monotonic()
    with _SOLVED_HTML_LOCK:
        entry = _SOLVED_HTML_CACHE.get(key)
        if not entry:
            return None
        if now - entry[0] > _SOLVED_HTML_TTL_SECS:
            _SOLVED_HTML_CACHE.pop(key, None)
            return None
        return entry[1]


def _best_thumbnail(obj: dict[str, Any]) -> str | None:
    single = obj.get("thumbnail") or obj.get("artwork_url")
    if isinstance(single, str) and single.startswith(("http://", "https://")):
        return single.replace("-large.", "-t500x500.") if "sndcdn.com" in single else single
    thumbs = obj.get("thumbnails")
    if isinstance(thumbs, list) and thumbs:
        for t in reversed(thumbs):
            if isinstance(t, dict) and isinstance(t.get("url"), str) and t["url"].startswith(("http://", "https://")):
                return t["url"]
    return None


def _get_soundcloud_client_id() -> str | None:
    global _SC_CLIENT_ID_CACHE
    if _SC_CLIENT_ID_CACHE:
        return _SC_CLIENT_ID_CACHE
    try:
        import yt_dlp
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "proxy": route_http.active_proxy() or ""}) as ydl:
            ie = ydl.get_info_extractor("Soundcloud")
            if ie is not None:
                ie.initialize()
                cid = getattr(ie, "_CLIENT_ID", None)
                if cid:
                    _SC_CLIENT_ID_CACHE = str(cid)
                    return _SC_CLIENT_ID_CACHE
    except Exception:
        pass
    return None


def _fetch_soundcloud_tracks_batch(track_ids: list[str], client_id: str, timeout: float = 5.0) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for start in range(0, len(track_ids), 50):
        batch = track_ids[start:start + 50]
        qs = urllib.parse.urlencode({"ids": ",".join(batch), "client_id": client_id})
        url = f"https://api-v2.soundcloud.com/tracks?{qs}"
        req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "application/json"})
        with route_http.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace"))
        if isinstance(payload, list):
            for item in payload:
                if isinstance(item, dict) and item.get("id") is not None:
                    result[str(item["id"])] = item
    return result


def hydrate_soundcloud_entries(info: dict[str, Any], raw_entries: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """Batch-hydrate SoundCloud set/profile stubs into full track metadata in ~400ms."""
    ids = [str(e.get("id")) for e in raw_entries[:100] if isinstance(e, dict) and e.get("id") is not None]
    if not ids:
        return None
    client_id = _get_soundcloud_client_id()
    if not client_id:
        return None
    try:
        hydrated_map = _fetch_soundcloud_tracks_batch(ids, client_id)
    except Exception:
        return None
    if not hydrated_map:
        return None

    album_title = str(info.get("album") or info.get("title") or "").strip()
    album_artist = str(info.get("album_artist") or info.get("uploader") or "").strip()
    album_thumb = _best_thumbnail(info)
    album_year = info.get("release_year")
    album_genre = str(info.get("genre") or "").strip()

    out: list[dict[str, Any]] = []
    for idx, stub in enumerate(raw_entries[:100], 1):
        if not isinstance(stub, dict):
            continue
        tid = str(stub.get("id") or "")
        full = hydrated_map.get(tid) or {}
        title = str(full.get("title") or stub.get("title") or f"Track {idx}").strip()
        entry_url = str(full.get("permalink_url") or stub.get("url") or "").strip()
        if not entry_url.startswith(("http://", "https://")):
            continue
        dur_ms = full.get("duration")
        duration = round(float(dur_ms) / 1000.0) if isinstance(dur_ms, (int, float)) and dur_ms > 0 else stub.get("duration")
        user = full.get("user") if isinstance(full.get("user"), dict) else {}
        artist = str(user.get("username") or album_artist or "").strip()
        thumb = _best_thumbnail(full) or album_thumb
        policy = str(full.get("policy") or "").upper()
        monetization = str(full.get("monetization_model") or "").upper()
        transcodings = ((full.get("media") or {}).get("transcodings") or []) if isinstance(full.get("media"), dict) else []
        drm_only = bool(transcodings) and all("encrypted" in str(t.get("format", {}).get("protocol") or "").lower() for t in transcodings if isinstance(t, dict))
        drm = policy == "BLOCK" or monetization == "SUB_HIGH_TIER" or drm_only
        out.append({
            "id": tid or str(idx),
            "title": title,
            "url": entry_url,
            "duration": duration,
            "track_number": idx,
            "artist": artist,
            "album": album_title,
            "album_artist": album_artist or artist,
            "release_year": album_year,
            "genre": str(full.get("genre") or album_genre or "").strip() or None,
            "thumbnail": thumb,
            "drm_protected": drm,
            "is_audio_only": True,
        })
    return out or None


def hydrate_bandcamp_album(
    url: str,
    timeout: float = 8.0,
    *,
    cookies: dict[str, str] | None = None,
    user_agent: str | None = None,
    challenge_out: list[str] | None = None,
) -> dict[str, Any] | None:
    """Fetch a Bandcamp album/track page (reusing solved browser HTML when available) and parse data-tralbum."""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if not (host == "bandcamp.com" or host.endswith(".bandcamp.com")):
        return None
    path_low = urllib.parse.urlsplit(url).path.lower()
    if "/album/" not in path_low and "/track/" not in path_low:
        return None
    body = get_cached_solved_html(url)
    if not body or not _TRALBUM_RE.search(body):
        try:
            from curl_cffi import requests as cffi_requests
            headers = {"User-Agent": user_agent} if user_agent else None
            resp = cffi_requests.get(url, proxies=route_http.curl_proxies(),
                impersonate="chrome", timeout=timeout,
                cookies=cookies or None, headers=headers,
            )
            if resp.status_code != 200:
                if challenge_out is not None and resp.status_code in {403, 503}:
                    snippet = (resp.text or "")[:4096].lower()
                    if any(tok in snippet for tok in ("client challenge", "<title>client challenge</title>", "captcha", "verify you are human")):
                        challenge_out.append(f"HTTP {resp.status_code} client challenge")
                return None
            body = resp.text
        except Exception:
            return None

    match = _TRALBUM_RE.search(body)
    if not match:
        if challenge_out is not None:
            snippet = (body or "")[:4096].lower()
            if "client challenge" in snippet or "<title>client challenge</title>" in snippet:
                challenge_out.append("HTTP 200 client challenge")
        return None
    try:
        tralbum = json.loads(_html.unescape(match.group(1)))
    except Exception:
        return None

    current = tralbum.get("current") if isinstance(tralbum.get("current"), dict) else {}
    album_title = str(current.get("title") or "").strip()
    artist = str(tralbum.get("artist") or current.get("artist") or "").strip()
    art_id = tralbum.get("art_id") or current.get("art_id")
    album_thumb = f"https://f4.bcbits.com/img/a{art_id}_10.jpg" if art_id else None
    rel_date = str(tralbum.get("album_release_date") or current.get("release_date") or "")
    year_m = re.search(r"\b(19\d{2}|20\d{2})\b", rel_date)
    release_year = int(year_m.group(1)) if year_m else None

    origin = f"{urllib.parse.urlsplit(url).scheme}://{urllib.parse.urlsplit(url).netloc}"
    entries: list[dict[str, Any]] = []
    for idx, track in enumerate(tralbum.get("trackinfo") or [], 1):
        if not isinstance(track, dict):
            continue
        title = str(track.get("title") or f"Track {idx}").strip()
        title_link = str(track.get("title_link") or "").strip()
        entry_url = urllib.parse.urljoin(origin, title_link) if title_link else url
        dur = track.get("duration")
        duration = round(float(dur)) if isinstance(dur, (int, float)) and dur > 0 else None
        tnum = int(track.get("track_num") or idx)
        file_map = track.get("file") if isinstance(track.get("file"), dict) else {}
        stream_url = next((str(v) for v in file_map.values() if isinstance(v, str) and v.startswith(("http://", "https://"))), None)
        has_stream = bool(stream_url)
        entries.append({
            "id": str(track.get("track_id") or track.get("id") or idx),
            "title": title,
            "url": entry_url,
            "stream_url": stream_url,
            "duration": duration,
            "track_number": tnum,
            "artist": str(track.get("artist") or artist or "").strip(),
            "album": album_title,
            "album_artist": artist,
            "release_year": release_year,
            "genre": None,
            "thumbnail": album_thumb,
            "drm_protected": not has_stream,
            "is_audio_only": True,
        })
    if not entries:
        return None
    return {
        "title": album_title or "Album",
        "uploader": artist,
        "description": str(current.get("about") or "").strip()[:180] or None,
        "duration": None,
        "thumbnail": album_thumb,
        "extractor": "bandcamp:album",
        "is_playlist": True,
        "playlist_count": len(entries),
        "entries": entries,
        "available_heights": [],
        "has_subtitles": False,
        "format_count": len(entries),
        "is_audio_collection": True,
    }


def entries_to_tree_items(title: str, entries: list[dict[str, Any]], *, is_audio: bool = False) -> list[dict[str, Any]]:
    """Build ProviderTreeItem-compatible list (root folder + ordered track/video leaves)."""
    root_name = title.strip() or "Playlist"
    root_id = "media-root"
    items: list[dict[str, Any]] = [
        {
            "item_id": root_id,
            "display_name": root_name,
            "relative_path": root_name,
            "size": None,
            "metadata": {
                "type": "folder",
                "node": root_id,
                "group_kind": "album" if is_audio else "playlist",
            },
        }
    ]
    for idx, entry in enumerate(entries, 1):
        tnum = int(entry.get("track_number") or idx)
        name = str(entry.get("title") or f"Item {tnum}").strip()
        drm = bool(entry.get("drm_protected"))
        badge = "DRM" if drm else (entry.get("quality_badge") or None)
        items.append({
            "item_id": str(entry.get("id") or f"item-{idx}"),
            "display_name": name,
            "relative_path": f"{root_name}/{tnum:02d} - {name}",
            "size": entry.get("filesize"),
            "source_url": entry.get("url"),
            "duration": entry.get("duration"),
            "track_number": tnum,
            "quality_badge": badge,
            "drm_protected": drm,
            "metadata": {
                "type": "file",
                "parent_id": root_id,
                "artist": entry.get("artist"),
                "album": entry.get("album") or root_name,
                "album_artist": entry.get("album_artist"),
                "release_year": entry.get("release_year"),
                "genre": entry.get("genre"),
                "thumbnail": entry.get("thumbnail"),
                "track_number": tnum,
                "track_total": len(entries),
                "drm_protected": drm,
            },
        })
    return items

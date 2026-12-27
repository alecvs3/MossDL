"""In-process media extractor utilizing yt-dlp for universal stream extraction.

Extracts direct audio/video streams, qualities, duration, and thumbnails without
executing external downloader binaries or downloading media payloads.
"""

from __future__ import annotations

import http.cookiejar
import importlib.util
import logging
import re
import shutil
import time
import urllib.parse
from typing import Any

from . import route_http
from .media_tools import _sanitize_filename, normalize_media_options
from .sponsor_segments import sponsor_ranges
from .models import ResolvedItem

logger = logging.getLogger(__name__)

# yt-dlp takes ~0.4 s to import; load it on first media link, not at engine start.
_HAS_YTDLP = importlib.util.find_spec("yt_dlp") is not None
_CACHED_EXTRACTORS: list[Any] | None = None
# Short-TTL cache of extracted yt-dlp info dicts so background inspection in
# Add Download is reused immediately when the user clicks Download.
_INFO_CACHE: dict[tuple[str, bool, str], tuple[float, dict[str, Any]]] = {}
_INFO_CACHE_TTL_SECS = 300.0

# Extractors that match general-purpose URL shorteners / outbound redirects rather
# than media pages and should be unwrapped by the shortlink pipeline instead.
_NON_MEDIA_EXTRACTORS = frozenset({"generic", "twitter:shortener", "FacebookRedirectURL"})

_CLIENT_CHALLENGE_MARKERS = (
    "client challenge",
    "got client challenge",
    "verify you are human",
    "attention required",
    "just a moment",
    "cloudflare",
    "captcha",
)


def is_client_challenge_error(message: str | None) -> bool:
    """Return True when a yt-dlp error indicates an anti-bot or CAPTCHA challenge."""
    low = str(message or "").lower()
    return any(marker in low for marker in _CLIENT_CHALLENGE_MARKERS)


def _inject_cookies_into_ydl(ydl: Any, url: str, cookies: dict[str, str] | None) -> None:
    """Seed yt-dlp's in-memory cookiejar with caller-provided session cookies."""
    if not cookies or not hasattr(ydl, "cookiejar"):
        return
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    if not host:
        return
    for name, value in cookies.items():
        if not name or value is None:
            continue
        cookie = http.cookiejar.Cookie(
            version=0,
            name=str(name),
            value=str(value),
            port=None,
            port_specified=False,
            domain=host,
            domain_specified=True,
            domain_initial_dot=False,
            path="/",
            path_specified=True,
            secure=url.lower().startswith("https://"),
            expires=None,
            discard=True,
            comment=None,
            comment_url=None,
            rest={},
        )
        ydl.cookiejar.set_cookie(cookie)

# Fast-path host matching so the very first paste of a major video/audio site
# classifies in <1ms without waiting ~1.3s for Python to cold-import yt_dlp.
_FAST_MEDIA_HOSTS = frozenset({
    "youtube.com", "youtu.be", "music.youtube.com", "m.youtube.com",
    "vimeo.com", "player.vimeo.com",
    "soundcloud.com", "m.soundcloud.com",
    "bandcamp.com",
    "twitch.tv", "clips.twitch.tv",
    "tiktok.com", "vm.tiktok.com",
    "dailymotion.com", "dai.ly",
    "odysee.com", "rumble.com", "streamable.com",
    "ted.com", "bilibili.com", "b23.tv",
    "mixcloud.com", "loom.com", "nicovideo.jp",
})


def _fast_media_host_match(url: str) -> bool:
    import urllib.parse
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower().removeprefix("www.")
    is_bandcamp = host == "bandcamp.com" or host.endswith(".bandcamp.com")
    if host not in _FAST_MEDIA_HOSTS and not is_bandcamp:
        return False
    path = parsed.path.lower()
    if host in ("youtube.com", "m.youtube.com", "music.youtube.com"):
        return path.startswith(("/watch", "/shorts/", "/live/", "/playlist", "/embed/"))
    if host == "youtu.be":
        return len(path.strip("/")) >= 6
    if host in ("soundcloud.com", "m.soundcloud.com"):
        parts = [p for p in path.split("/") if p]
        return len(parts) >= 1
    if is_bandcamp:
        return "/album/" in path or "/track/" in path
    return len(path.strip("/")) > 0


# yt-dlp's StripchatIE matches `stripchat.com/<id>` only, rejecting localized
# subdomains such as `fr.stripchat.com/<id>`, `pt-br.stripchat.com/<id>`,
# `m.stripchat.com/<id>`, or `www.stripchat.com/<id>` (#20).
_STRIPCHAT_LOCALIZED_RE = re.compile(
    r"^(https?://)(?:www|m|[a-z]{2,3}(?:-[a-z]{2})?)\.stripchat\.com(/[^/?#]+.*)$",
    re.IGNORECASE,
)


def _normalize_extractor_url(url: str) -> str:
    """Normalize localized media URLs whose yt-dlp extractor only matches the apex domain."""
    if not url:
        return url
    match = _STRIPCHAT_LOCALIZED_RE.match(url.strip())
    if match:
        return f"{match.group(1)}stripchat.com{match.group(2)}"
    return url


def _ytdlp() -> Any:
    import yt_dlp
    return yt_dlp


def _extractors() -> list[Any]:
    global _CACHED_EXTRACTORS
    if _CACHED_EXTRACTORS is None:
        _CACHED_EXTRACTORS = list(_ytdlp().extractor.gen_extractors())
    return _CACHED_EXTRACTORS


def _max_range_for(fmt: dict[str, Any]) -> int | None:
    max_range: int | None = None
    chunk_opt = fmt.get("http_chunk_size")
    if chunk_opt:
        try:
            val = int(chunk_opt)
            if val > 0:
                max_range = val
        except (TypeError, ValueError):
            pass
    url_lower = str(fmt.get("url") or "").lower()
    if "googlevideo.com" in url_lower and "c=android_vr" in url_lower:
        yt_cap = 1024 * 1024
        max_range = min(max_range, yt_cap) if max_range else yt_cap
    filesize = fmt.get("filesize")
    if max_range and isinstance(filesize, (int, float)) and 0 < int(filesize) < max_range:
        max_range = int(filesize)
    return max_range


def _choose_auto_container(v_ext: str, a_ext: str, vcodec: str, acodec: str) -> str:
    vc, ac = vcodec.lower(), acodec.lower()
    if v_ext == "mp4" and a_ext in ("m4a", "mp4") and not any(k in ac for k in ("opus", "vorbis")):
        return "mp4"
    if v_ext == "webm" and a_ext == "webm" and any(k in vc for k in ("vp8", "vp9", "av01")):
        return "webm"
    if any(k in vc for k in ("avc1", "h264")) and any(k in ac for k in ("mp4a", "aac")):
        return "mp4"
    return "mkv"


def _parse_formats(raw_formats: list[dict[str, Any]], fallback_ext: str) -> list[dict[str, Any]]:
    formats: list[dict[str, Any]] = []
    for fmt in raw_formats:
        fmt_url = fmt.get("url")
        if not fmt_url:
            continue
        proto = str(fmt.get("protocol") or "https").lower()
        if proto not in ("https", "http", "m3u8", "m3u8_native"):
            continue
        vcodec = str(fmt.get("vcodec") or "none")
        acodec = str(fmt.get("acodec") or "none")
        # Audio-only sites (e.g. SoundCloud) sometimes omit vcodec/acodec on mp3/opus/hls formats.
        if vcodec == "none" and acodec == "none" and str(fmt.get("ext") or "").lower() in ("mp3", "m4a", "opus", "ogg", "flac", "wav", "aac"):
            acodec = str(fmt.get("ext"))
        is_video = vcodec != "none"
        is_audio = acodec != "none"
        height = fmt.get("height")
        formats.append({
            "format_id": str(fmt.get("format_id") or ""),
            "ext": str(fmt.get("ext") or fallback_ext),
            "url": fmt_url,
            "height": int(height) if isinstance(height, (int, float)) else None,
            "resolution": f"{int(height)}p" if isinstance(height, (int, float)) else ("audio only" if not is_video else "unknown"),
            "fps": fmt.get("fps") or 0,
            "tbr": float(fmt.get("tbr") or fmt.get("vbr") or fmt.get("abr") or 0),
            "abr": float(fmt.get("abr") or fmt.get("tbr") or 0),
            "filesize": fmt.get("filesize") or fmt.get("filesize_approx"),
            "vcodec": vcodec,
            "acodec": acodec,
            "is_video": is_video,
            "is_audio": is_audio,
            "protocol": proto,
            "is_hls": proto in ("m3u8", "m3u8_native"),
            "http_headers": fmt.get("http_headers") or {},
            "http_chunk_size": (fmt.get("downloader_options") or {}).get("http_chunk_size"),
        })
    return formats


def _pick_best_video(candidates: list[dict[str, Any]], max_height: int | None, container: str) -> dict[str, Any] | None:
    if not candidates:
        return None
    within = [f for f in candidates if max_height is None or (f.get("height") or 0) <= max_height]
    pool = within or candidates

    def score(f: dict[str, Any]) -> tuple[int, int, int, float, float]:
        vc = f["vcodec"].lower()
        compat = 0
        if container == "mp4":
            compat = 2 if ("avc1" in vc or "h264" in vc) else (1 if f["ext"] == "mp4" else 0)
        elif container == "webm":
            compat = 2 if f["ext"] == "webm" else 0
        # Prefer standard clients over android_vr when resolution & codec tie
        client_pref = 0 if "c=android_vr" in str(f.get("url") or "").lower() else 1
        return (int(f.get("height") or 0), compat, client_pref, float(f.get("fps") or 0), float(f.get("tbr") or 0))

    return max(pool, key=score)


def _pick_best_audio(candidates: list[dict[str, Any]], container: str, audio_format: str = "best") -> dict[str, Any] | None:
    if not candidates:
        return None

    def score(f: dict[str, Any]) -> tuple[int, float]:
        ac = f["acodec"].lower()
        compat = 0
        if container == "mp4" or audio_format == "m4a":
            compat = 2 if ("mp4a" in ac or "aac" in ac or f["ext"] == "m4a") else 0
        elif container == "webm" or audio_format == "opus":
            compat = 2 if ("opus" in ac or f["ext"] == "webm") else 0
        return (compat, float(f.get("abr") or f.get("tbr") or 0))

    return max(candidates, key=score)


class MediaExtractor:
    """Delegated media extraction engine covering 1,800+ streaming and video sites."""

    def __init__(self, timeout: float = 15.0) -> None:
        self.timeout = timeout
        self.available = _HAS_YTDLP
        self.last_error: str | None = None

    def can_handle(self, url: str) -> bool:
        """Quick check if yt-dlp has a matching non-generic extractor for the URL."""
        if not self.available or not url:
            return False
        url = _normalize_extractor_url(url)
        from .shortlinks import is_path_scoped_shortlink
        if is_path_scoped_shortlink(url):
            return False
        from .extractor_index import lookup_url
        lookup = lookup_url(url)
        if not lookup["ytdlp"]:
            return False
        if _fast_media_host_match(url):
            return True
        try:
            for ie in _extractors():
                if ie.IE_NAME not in _NON_MEDIA_EXTRACTORS and ie.suitable(url):
                    return True
        except Exception:
            pass
        return False

    def _build_ydl_opts(
        self,
        opts: dict[str, Any],
        extra_opts: dict[str, Any] | None = None,
        *,
        flat: bool = False,
        user_agent: str | None = None,
    ) -> dict[str, Any]:
        ydl_opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "extract_flat": "in_playlist" if flat else False,
            "noplaylist": opts.get("mediaPlaylist") != "all",
            "socket_timeout": self.timeout,
            "proxy": route_http.active_proxy() or "",
            # Skip slow HLS m3u8 manifest fetches (~2s saved) and translated subtitle
            # bloat; DASH HTTPS formats already include full 2160p/1080p/audio streams.
            "extractor_args": {
                "youtube": {
                    "player_client": ["default"],
                    "skip": ["hls", "translated_subs"],
                }
            },
        }
        if user_agent:
            ydl_opts["http_headers"] = {"User-Agent": user_agent}
        browser = opts.get("mediaCookiesBrowser")
        if browser:
            ydl_opts["cookiesfrombrowser"] = (browser,)
        # Enable an installed JS runtime (deno or node) so yt-dlp can solve
        # YouTube EJS / n-signature challenges without falling back to degraded clients.
        js_runtimes: dict[str, dict[str, Any]] = {}
        if shutil.which("deno"):
            js_runtimes["deno"] = {}
        if shutil.which("node"):
            js_runtimes["node"] = {}
        if js_runtimes:
            ydl_opts["js_runtimes"] = js_runtimes
        if extra_opts:
            ydl_opts.update(extra_opts)
        return ydl_opts

    def _get_info(
        self,
        url: str,
        opts: dict[str, Any],
        extra_opts: dict[str, Any] | None = None,
        *,
        flat: bool = False,
        timeout_override: float | None = None,
        cookies: dict[str, str] | None = None,
        user_agent: str | None = None,
    ) -> dict[str, Any] | None:
        url = _normalize_extractor_url(url)
        cache_key = (url, opts.get("mediaPlaylist") == "all", str(opts.get("mediaCookiesBrowser") or ""))
        now = time.monotonic()
        if not extra_opts and not cookies:
            cached = _INFO_CACHE.get(cache_key)
            if cached and (now - cached[0]) < _INFO_CACHE_TTL_SECS:
                return cached[1]
        merged_extra = dict(extra_opts or {})
        if timeout_override is not None:
            merged_extra.setdefault("socket_timeout", timeout_override)
        ydl_opts = self._build_ydl_opts(opts, merged_extra or None, flat=flat, user_agent=user_agent)
        with _ytdlp().YoutubeDL(ydl_opts) as ydl:
            _inject_cookies_into_ydl(ydl, url, cookies)
            info = ydl.extract_info(url, download=False)
            if not info:
                return None
            if not extra_opts and not flat and not cookies:
                if len(_INFO_CACHE) >= 32:
                    oldest = min(_INFO_CACHE, key=lambda k: _INFO_CACHE[k][0])
                    _INFO_CACHE.pop(oldest, None)
                _INFO_CACHE[cache_key] = (now, info)
            return info

    def inspect_media(
        self,
        url: str,
        *,
        media_options: dict[str, Any] | None = None,
        cookies: dict[str, str] | None = None,
        user_agent: str | None = None,
    ) -> dict[str, Any] | None:
        """Fast metadata, available heights, and hydrated playlist/album tree items."""
        if not self.available or not url:
            return None
        self.last_error = None
        from .extractor_index import lookup_url
        from .media_hydrator import (
            _best_thumbnail,
            entries_to_tree_items,
            hydrate_bandcamp_album,
            hydrate_soundcloud_entries,
        )

        # Fast-path Bandcamp album (~1.5s single GET via curl_cffi vs 23s in yt-dlp)
        bc = hydrate_bandcamp_album(url, cookies=cookies, user_agent=user_agent)
        if bc is not None:
            bc["tree_items"] = entries_to_tree_items(bc["title"], bc["entries"], is_audio=True)
            return bc

        # Fast-path YouTube single video (~500-800ms single GET vs ~6s in yt-dlp),
        # while warming _INFO_CACHE in the background so clicking Download stays instant.
        from .youtube_fast_inspect import hydrate_youtube_watch_fast
        yt_fast = hydrate_youtube_watch_fast(
            url, media_options=media_options, cookies=cookies, user_agent=user_agent
        )
        if yt_fast is not None:
            if not cookies:
                opts_warm = normalize_media_options(media_options)
                def _warm_yt_cache() -> None:
                    try:
                        info = self._get_info(url, opts_warm, flat=True, timeout_override=8.0, user_agent=user_agent)
                        if info:
                            ck = (url, opts_warm.get("mediaPlaylist") == "all", str(opts_warm.get("mediaCookiesBrowser") or ""))
                            _INFO_CACHE[ck] = (time.monotonic(), info)
                    except Exception:
                        pass
                import threading
                threading.Thread(target=_warm_yt_cache, name="yt-inspect-warm", daemon=True).start()
            return yt_fast

        opts = normalize_media_options(media_options)
        is_audio_host = bool(lookup_url(url).get("audio_only"))
        try:
            # Always use extract_flat="in_playlist" so playlists/sets/channels return in ~1s
            # while single videos still return full formats and cache for instant Download!
            info = self._get_info(
                url, opts, flat=True, timeout_override=6.0, cookies=cookies, user_agent=user_agent
            )
            if not info:
                return None
            is_playlist = info.get("_type") == "playlist" or bool(info.get("entries"))
            # Cache full single-video info so Download skips re-extracting.
            if not is_playlist and not cookies:
                cache_key = (url, opts.get("mediaPlaylist") == "all", str(opts.get("mediaCookiesBrowser") or ""))
                _INFO_CACHE[cache_key] = (time.monotonic(), info)
            raw_entries = list(info.get("entries") or []) if is_playlist else []
            extractor_name = str(info.get("extractor") or info.get("extractor_key") or "").lower()
            is_soundcloud = "soundcloud" in extractor_name
            is_audio_collection = is_audio_host or is_soundcloud or "bandcamp" in extractor_name or "mixcloud" in extractor_name

            entries_out: list[dict[str, Any]] = []
            if is_playlist and is_soundcloud and raw_entries:
                hydrated = hydrate_soundcloud_entries(info, raw_entries)
                if hydrated:
                    entries_out = hydrated

            if is_playlist and not entries_out:
                album_title = str(info.get("album") or info.get("title") or "").strip()
                album_artist = str(info.get("album_artist") or info.get("uploader") or info.get("channel") or "").strip()
                album_thumb = _best_thumbnail(info)
                for idx, entry in enumerate(raw_entries[:100], 1):
                    if not isinstance(entry, dict):
                        continue
                    entry_url = str(entry.get("url") or entry.get("webpage_url") or "").strip()
                    if not entry_url:
                        continue
                    if not entry_url.startswith(("http://", "https://")) and entry.get("ie_key", "").lower() == "youtube":
                        entry_url = f"https://www.youtube.com/watch?v={entry_url}"
                    if not entry_url.startswith(("http://", "https://")):
                        continue
                    raw_title = str(entry.get("title") or "").strip()
                    if not raw_title:
                        slug = entry_url.rstrip("/").rsplit("/", 1)[-1]
                        raw_title = slug.replace("-", " ").replace("_", " ").strip() or f"Item {idx}"
                    entries_out.append({
                        "id": str(entry.get("id") or idx),
                        "title": raw_title,
                        "url": entry_url,
                        "duration": entry.get("duration"),
                        "track_number": int(entry.get("playlist_index") or idx),
                        "artist": str(entry.get("artist") or entry.get("uploader") or entry.get("channel") or album_artist or "").strip(),
                        "album": album_title,
                        "album_artist": album_artist,
                        "release_year": entry.get("release_year") or info.get("release_year"),
                        "genre": entry.get("genre") or info.get("genre"),
                        "thumbnail": _best_thumbnail(entry) or album_thumb,
                        "drm_protected": False,
                        "is_audio_only": is_audio_collection,
                    })

            first = raw_entries[0] if raw_entries and isinstance(raw_entries[0], dict) else info
            formats = _parse_formats(first.get("formats") or [], str(first.get("ext") or "mp4"))
            heights = sorted({f["height"] for f in formats if f.get("is_video") and f.get("height")}, reverse=True)
            has_subs = bool(first.get("subtitles") or first.get("automatic_captions"))
            desc = str(info.get("description") or first.get("description") or "").strip()
            if len(desc) > 180:
                desc = desc[:177].rstrip() + "…"
            title_out = str(info.get("title") or first.get("title") or "Video")
            tree_items = entries_to_tree_items(title_out, entries_out, is_audio=is_audio_collection) if (is_playlist and entries_out) else []
            return {
                "title": title_out,
                "uploader": str(info.get("uploader") or first.get("uploader") or info.get("channel") or ""),
                "description": desc or None,
                "duration": None if is_playlist else first.get("duration"),
                "thumbnail": _best_thumbnail(info) or _best_thumbnail(first),
                "extractor": info.get("extractor") or first.get("extractor"),
                "is_playlist": is_playlist,
                "is_audio_collection": is_audio_collection or (not is_playlist and bool(formats) and not heights),
                "playlist_count": len(raw_entries) if is_playlist else 1,
                "entries": entries_out,
                "tree_items": tree_items,
                "available_heights": heights,
                "has_subtitles": has_subs,
                "format_count": len(formats),
            }
        except Exception as exc:
            self.last_error = str(exc).strip()
            logger.debug("yt-dlp inspection failed for %s: %s", url, exc)
            return None

    def extract(
        self,
        url: str,
        *,
        select_format: str = "best",
        extra_opts: dict[str, Any] | None = None,
        media_options: dict[str, Any] | None = None,
        ffmpeg_available: bool = False,
        cookies: dict[str, str] | None = None,
        user_agent: str | None = None,
    ) -> dict[str, Any] | None:
        """Extract media metadata and direct stream URLs (single-stream or DASH mux pair)."""
        if not self.available or not url:
            return None

        self.last_error = None
        opts = normalize_media_options(media_options)
        track_meta = (media_options or {}).get("trackMetadata") if isinstance(media_options, dict) else None
        # Bandcamp fast/cleared-HTML path: reuse browser-solved data-tralbum directly
        # when yt-dlp would otherwise be blocked by Fastly's client challenge.
        try:
            from .media_hydrator import hydrate_bandcamp_album
            bc_challenges: list[str] = []
            bc = hydrate_bandcamp_album(
                url,
                cookies=cookies,
                user_agent=user_agent,
                challenge_out=bc_challenges,
            )
            if bc_challenges and not bc:
                self.last_error = "Got client challenge webpage response"
                logger.info(
                    "[BANDCAMP_CHALLENGE_SHORTCIRCUIT] %s (%s); skipping yt-dlp",
                    url,
                    bc_challenges[0],
                )
                return None
            if bc and bc.get("entries"):
                playable = [e for e in bc["entries"] if e.get("stream_url")]
                if playable:
                    headers = {"User-Agent": user_agent} if user_agent else {}
                    album_title = str(bc.get("title") or "").strip()
                    album_artist = str(bc.get("uploader") or "").strip()
                    resolved_items: list[ResolvedItem] = []
                    for idx, e in enumerate(playable, 1):
                        raw_title = str(e.get("title") or f"Track {idx}").strip()
                        track_num = int(e.get("track_number") or idx)
                        safe_track = _sanitize_filename(raw_title)
                        display_name = (
                            f"{track_num:02d} - {safe_track}.mp3"
                            if len(playable) > 1
                            else f"{safe_track}.mp3"
                        )
                        resolved_items.append(
                            ResolvedItem(
                                provider="media",
                                source_url=str(e.get("url") or url),
                                display_name=display_name,
                                direct_url=str(e["stream_url"]),
                                headers=headers,
                                metadata={
                                    "title": raw_title,
                                    "uploader": str(e.get("artist") or album_artist),
                                    "album": album_title,
                                    "track_number": track_num,
                                    "thumbnail": e.get("thumbnail") or bc.get("thumbnail"),
                                    "extractor": "bandcamp",
                                },
                            )
                        )
                    first_item = resolved_items[0]
                    return {
                        "source_url": url,
                        "title": album_title or first_item.metadata["title"],
                        "uploader": album_artist,
                        "thumbnail": bc.get("thumbnail"),
                        "extractor": "bandcamp",
                        "direct_url": first_item.direct_url,
                        "display_name": first_item.display_name,
                        "headers": headers,
                        "resolved_item": first_item,
                        "resolved_items": resolved_items,
                    }
        except Exception:
            pass
        try:
            info = self._get_info(url, opts, extra_opts, cookies=cookies, user_agent=user_agent)
            if not info:
                return None
            return self._build_extraction_result(
                url,
                info,
                select_format=select_format,
                opts=opts,
                ffmpeg_available=ffmpeg_available,
                track_metadata=track_meta if isinstance(track_meta, dict) else None,
            )
        except Exception as exc:
            msg = str(exc).strip()
            self.last_error = msg
            logger.warning("yt-dlp extraction failed for %s: %s", url, msg)
            return None

    def _build_extraction_result(
        self,
        url: str,
        info: dict[str, Any],
        *,
        select_format: str,
        opts: dict[str, Any],
        ffmpeg_available: bool,
        track_metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any] | None:
        from .media_classifier import classify_media

        title = str(info.get("title") or "media_stream")
        uploader = str(info.get("uploader") or "")
        duration = info.get("duration")
        thumbnail = info.get("thumbnail")
        fallback_ext = str(info.get("ext") or "mp4")

        formats = _parse_formats(info.get("formats") or [], fallback_ext)
        mode = opts["mediaMode"]
        max_height = int(opts["mediaMaxResolution"]) if opts["mediaMaxResolution"].isdigit() else None
        container = opts["mediaContainer"]
        audio_fmt = opts["mediaAudioFormat"]
        audio_bitrate = opts["mediaAudioBitrate"]
        embed_meta = bool(opts["mediaEmbedMetadata"])
        cuts = sponsor_ranges(info) if opts["mediaSkipSponsors"] and ffmpeg_available else []

        progressive = [f for f in formats if f["is_video"] and f["is_audio"] and not f.get("is_hls")]
        video_only = [f for f in formats if f["is_video"] and not f["is_audio"] and not f.get("is_hls")]
        audio_only = [f for f in formats if f["is_audio"] and not f["is_video"] and not f.get("is_hls")]
        hls_formats = [f for f in formats if f.get("is_hls")]
        if not audio_only and hls_formats and ffmpeg_available:
            audio_only = [f for f in hls_formats if f["is_audio"] and not f["is_video"]] or hls_formats
        if not progressive and not video_only and hls_formats and ffmpeg_available:
            progressive = [f for f in hls_formats if f["is_video"]] or hls_formats

        has_video_streams = bool(progressive or video_only) and mode != "audio_only"
        tag_record = classify_media(
            info,
            track_metadata=track_metadata,
            has_video=has_video_streams,
            source_url=url,
        )
        safe_title = _sanitize_filename(tag_record.filename_stem or title)
        output_subfolder = (
            tag_record.subfolder
            if tag_record.content_class in {"music_album", "podcast_episode", "video_series"}
            else ""
        )
        media_tags_dict = tag_record.to_dict()

        def _make_item(fmt: dict[str, Any], display_name: str, media_mux: dict[str, Any] | None = None,
                       track_role: str | None = None) -> ResolvedItem:
            meta: dict[str, Any] = {
                "title": tag_record.title or title,
                "uploader": tag_record.artist or uploader,
                "duration": duration,
                "thumbnail": tag_record.thumbnail_url or thumbnail,
                "extractor": info.get("extractor"),
                "format_id": fmt.get("format_id"),
                "resolution": fmt.get("resolution"),
                "media_tags": media_tags_dict,
                "embed_metadata": embed_meta,
            }
            if cuts:
                meta["cut_ranges"] = cuts
            if track_role:
                meta["media_track"] = track_role
            rel_path = ""
            if fmt.get("is_hls"):
                out_name = (media_mux or {}).get("output_name") or display_name
                hls_ext = out_name.rsplit(".", 1)[-1] if "." in out_name else (fmt.get("ext") or "mp4")
                if hls_ext == "m3u8":
                    hls_ext = "m4a" if not fmt.get("is_video") else "mp4"
                    out_name = f"{safe_title}.{hls_ext}"
                meta["media_hls"] = {
                    "url": fmt["url"],
                    "headers": fmt.get("http_headers") or {},
                    "output_name": out_name,
                    "action": (media_mux or {}).get("action", "hls_copy"),
                    "container": hls_ext,
                    "audio_format": (media_mux or {}).get("audio_format"),
                    "audio_bitrate": (media_mux or {}).get("audio_bitrate"),
                    "title": tag_record.title or title,
                    "uploader": tag_record.artist or uploader,
                    "embed_metadata": embed_meta,
                }
                display_name = out_name
                rel_path = output_subfolder
            elif media_mux:
                if output_subfolder:
                    media_mux = {**media_mux, "output_subfolder": output_subfolder}
                meta["media_mux"] = media_mux
            else:
                rel_path = output_subfolder
            cap = _max_range_for(fmt)
            if cap and not fmt.get("is_hls"):
                meta["max_range_bytes"] = cap
            return ResolvedItem(
                provider="media",
                source_url=url,
                display_name=display_name,
                direct_url=fmt["url"],
                size=fmt.get("filesize"),
                headers=fmt.get("http_headers") or {},
                relative_path=rel_path,
                postprocess={},
                metadata=meta,
            )

        # Explicit format_id override (e.g. from Explore or manual selection).
        if select_format and select_format != "best":
            picked = next((f for f in formats if f["format_id"] == select_format), None)
            if picked:
                ext = picked["ext"]
                item = _make_item(picked, f"{safe_title}.{ext}")
                return {
                    "source_url": url, "title": title, "duration": duration, "thumbnail": thumbnail,
                    "selected_url": picked["url"], "selected_format": picked, "formats": formats,
                    "resolved_item": item, "resolved_items": [item],
                }

        # Mode 1: Audio only
        if mode == "audio_only":
            best_a = _pick_best_audio(audio_only or progressive, container, audio_fmt)
            if not best_a:
                return None
            needs_convert = ffmpeg_available and audio_fmt != "best" and audio_fmt != best_a["ext"]
            if needs_convert:
                final_name = f"{safe_title}.{audio_fmt}"
                temp_name = f".{safe_title}.audio.{best_a['ext']}"
                pp = {
                    "type": "media_mux", "action": "audio_convert", "output_name": final_name,
                    "audio_format": audio_fmt, "audio_bitrate": audio_bitrate,
                    "title": title, "uploader": uploader, "embed_metadata": embed_meta,
                }
                item = _make_item(best_a, temp_name, media_mux=pp, track_role="audio")
            else:
                item = _make_item(best_a, f"{safe_title}.{best_a['ext']}")
            return {
                "source_url": url, "title": title, "duration": duration, "thumbnail": thumbnail,
                "selected_url": best_a["url"], "selected_format": best_a, "formats": formats,
                "resolved_item": item, "resolved_items": [item],
            }

        # Mode 2: Video only
        if mode == "video_only":
            best_v = _pick_best_video(video_only or progressive, max_height, container)
            if not best_v:
                return None
            out_ext = best_v["ext"] if container == "auto" else container
            if ffmpeg_available and out_ext != best_v["ext"]:
                pp = {
                    "type": "media_mux", "action": "remux", "output_name": f"{safe_title}.{out_ext}",
                    "container": out_ext, "vcodec": best_v["vcodec"], "acodec": "none",
                    "title": title, "uploader": uploader, "embed_metadata": embed_meta,
                }
                item = _make_item(best_v, f".{safe_title}.video.{best_v['ext']}", media_mux=pp, track_role="video")
            else:
                item = _make_item(best_v, f"{safe_title}.{best_v['ext']}")
            return {
                "source_url": url, "title": title, "duration": duration, "thumbnail": thumbnail,
                "selected_url": best_v["url"], "selected_format": best_v, "formats": formats,
                "resolved_item": item, "resolved_items": [item],
            }

        # Mode 3: Video + Audio (default)
        best_prog = _pick_best_video(progressive, max_height, container)
        best_dash_v = _pick_best_video(video_only, max_height, container) if ffmpeg_available else None
        best_dash_a = _pick_best_audio(audio_only, container) if (ffmpeg_available and best_dash_v) else None

        use_dash = (
            ffmpeg_available
            and best_dash_v is not None
            and best_dash_a is not None
            and (
                best_prog is None
                or (best_dash_v.get("height") or 0) > (best_prog.get("height") or 0)
            )
        )

        if use_dash and best_dash_v and best_dash_a:
            out_ext = (
                _choose_auto_container(best_dash_v["ext"], best_dash_a["ext"], best_dash_v["vcodec"], best_dash_a["acodec"])
                if container == "auto" else container
            )
            final_name = f"{safe_title}.{out_ext}"
            pp = {
                "type": "media_mux", "action": "mux", "output_name": final_name,
                "container": out_ext, "vcodec": best_dash_v["vcodec"], "acodec": best_dash_a["acodec"],
                "title": title, "uploader": uploader, "embed_metadata": embed_meta,
            }
            v_item = _make_item(best_dash_v, f".{safe_title}.video.{best_dash_v['ext']}", media_mux=pp, track_role="video")
            a_item = _make_item(best_dash_a, f".{safe_title}.audio.{best_dash_a['ext']}", media_mux=pp, track_role="audio")
            return {
                "source_url": url, "title": title, "duration": duration, "thumbnail": thumbnail,
                "selected_url": best_dash_v["url"], "selected_format": best_dash_v, "formats": formats,
                "resolved_item": v_item, "resolved_items": [v_item, a_item],
            }

        best_single = best_prog or (_pick_best_audio(audio_only, container, audio_fmt) if audio_only else None) or (formats[-1] if formats else None)
        if not best_single:
            root_url = info.get("url")
            if not root_url:
                return None
            best_single = {
                "format_id": "", "ext": fallback_ext, "url": root_url, "height": None,
                "resolution": "unknown", "filesize": info.get("filesize"),
                "vcodec": "unknown", "acodec": "unknown", "http_headers": info.get("http_headers") or {},
            }

        out_ext = best_single["ext"] if container == "auto" else container
        if ffmpeg_available and out_ext != best_single["ext"]:
            pp = {
                "type": "media_mux", "action": "remux", "output_name": f"{safe_title}.{out_ext}",
                "container": out_ext, "vcodec": best_single.get("vcodec", ""), "acodec": best_single.get("acodec", ""),
                "title": title, "uploader": uploader, "embed_metadata": embed_meta,
            }
            item = _make_item(best_single, f".{safe_title}.raw.{best_single['ext']}", media_mux=pp, track_role="video")
        else:
            item = _make_item(best_single, f"{safe_title}.{best_single['ext']}")
        return {
            "source_url": url, "title": title, "duration": duration, "thumbnail": thumbnail,
            "selected_url": best_single["url"], "selected_format": best_single, "formats": formats,
            "resolved_item": item, "resolved_items": [item],
        }

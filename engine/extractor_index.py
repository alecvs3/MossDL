"""O(1) static host lookup index for yt-dlp and gallery-dl extractors.

Loaded once from `plugins/extractor_hosts.json` (<0.2 ms per URL lookup) so
first-paste classification never pays the ~1.3 s cold import cost of yt-dlp
or gallery-dl on unrelated URLs.
"""
from __future__ import annotations

import json
import urllib.parse
from pathlib import Path
from typing import Any

# 14 thin legacy cyberdrop-import scrapers demoted in favor of yt-dlp / gallery-dl.
# First-party cloud & file-host plugins (MEGA, GoFile, Pixeldrain, Transfer.it,
# MediaFire, DataNodes, Bunkr, Cyberfile, etc.) remain untouched at Tier 1.
DEMOTED_TO_MEDIA_PLUGINS: frozenset[str] = frozenset({
    "bandcamp",
    "twitch",
    "tiktok",
    "twitter",
    "pinterest",
    "flickr",
    "imgur",
    "dailymotion",
    "odysee",
    "rumble",
    "vsco",
    "clyp_it",
    "whyp_it",
    "streamable",
})

# Path-scoped redirect endpoints that must remain shortlinks, never media/gallery.
_REDIRECT_PATHS: dict[str, tuple[str, ...]] = {
    "youtube.com": ("/redirect",),
    "m.youtube.com": ("/redirect",),
    "steamcommunity.com": ("/linkfilter",),
}

_DEFAULT_AUDIO_HOSTS: frozenset[str] = frozenset({
    "anchor.fm", "audioboom.com", "audiomack.com", "bandcamp.com",
    "bandlab.com", "buzzsprout.com", "clyp.it", "fm4.orf.at", "hearthis.at",
    "ivoox.com", "jamendo.com", "m.soundcloud.com", "mixcloud.com", "nts.live",
    "on.soundcloud.com", "podbean.com", "podomatic.com", "radioparadise.com",
    "simplecast.com", "soundcloud.com", "spreaker.com", "transistor.fm",
    "tunein.com", "whyp.it",
})

_INDEX_CACHE: dict[str, Any] | None = None


def _index_path() -> Path:
    return Path(__file__).resolve().parents[1] / "plugins" / "extractor_hosts.json"


def load_extractor_index() -> dict[str, Any]:
    global _INDEX_CACHE
    if _INDEX_CACHE is not None:
        return _INDEX_CACHE
    path = _index_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        _INDEX_CACHE = {
            "ytdlp_hosts": frozenset(raw.get("ytdlp_hosts") or ()),
            "gallerydl_hosts": frozenset(raw.get("gallerydl_hosts") or ()),
            "audio_hosts": frozenset(raw.get("audio_hosts") or _DEFAULT_AUDIO_HOSTS),
            "route_preference": dict(raw.get("route_preference") or {}),
        }
    except Exception:
        _INDEX_CACHE = {
            "ytdlp_hosts": frozenset({
                "youtube.com", "youtu.be", "music.youtube.com", "vimeo.com",
                "soundcloud.com", "bandcamp.com", "twitch.tv", "tiktok.com",
                "dailymotion.com", "odysee.com", "rumble.com", "streamable.com",
                "bilibili.com", "mixcloud.com", "ted.com", "loom.com",
            }),
            "gallerydl_hosts": frozenset({
                "instagram.com", "pinterest.com", "flickr.com", "imgur.com",
                "vsco.co", "pixiv.net", "deviantart.com", "artstation.com",
                "danbooru.donmai.us", "gelbooru.com", "tumblr.com", "bsky.app",
            }),
            "audio_hosts": _DEFAULT_AUDIO_HOSTS,
            "route_preference": {},
        }
    return _INDEX_CACHE


def _host_candidates(host: str) -> list[str]:
    """Return host and its parent domain suffixes (e.g. c418.bandcamp.com -> [c418.bandcamp.com, bandcamp.com])."""
    h = host.lower().strip(".").removeprefix("www.")
    if not h:
        return []
    parts = h.split(".")
    out = [h]
    for i in range(1, len(parts) - 1):
        out.append(".".join(parts[i:]))
    return out


def is_redirect_endpoint(url: str) -> bool:
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower().removeprefix("www.")
    path = parsed.path.lower()
    prefixes = _REDIRECT_PATHS.get(host)
    return bool(prefixes and any(path.startswith(p) for p in prefixes))


def lookup_url(url: str) -> dict[str, Any]:
    """O(1) static host lookup returning yt-dlp / gallery-dl candidacy, audio hint, and preference."""
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme.lower() not in {"http", "https"}:
        return {"ytdlp": False, "gallerydl": False, "audio_only": False, "preference": None, "matched_host": None}
    if is_redirect_endpoint(url):
        return {"ytdlp": False, "gallerydl": False, "audio_only": False, "preference": None, "matched_host": None}

    idx = load_extractor_index()
    yt_hosts: frozenset[str] = idx["ytdlp_hosts"]
    gdl_hosts: frozenset[str] = idx["gallerydl_hosts"]
    audio_hosts: frozenset[str] = idx.get("audio_hosts") or _DEFAULT_AUDIO_HOSTS
    prefs: dict[str, str] = idx["route_preference"]

    candidates = _host_candidates(parsed.hostname or "")
    matched_yt = next((c for c in candidates if c in yt_hosts), None)
    matched_gdl = next((c for c in candidates if c in gdl_hosts), None)
    matched_audio = next((c for c in candidates if c in audio_hosts), None)
    pref = next((prefs[c] for c in candidates if c in prefs), None)
    return {
        "ytdlp": matched_yt is not None,
        "gallerydl": matched_gdl is not None,
        "audio_only": matched_audio is not None,
        "preference": pref,
        "matched_host": matched_yt or matched_gdl,
    }

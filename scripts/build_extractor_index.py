#!/usr/bin/env python3
"""Build plugins/extractor_hosts.json from installed yt-dlp and gallery-dl extractors.

Provides an O(1) (<0.2 ms) host lookup index so first-paste URL classification
never pays the ~1.3 s cold import cost of yt-dlp or gallery-dl.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_PATH = REPO_ROOT / "plugins" / "extractor_hosts.json"

_SKIP_YTDLP = frozenset({"generic", "twitter:shortener", "FacebookRedirectURL"})
_SKIP_GALLERYDL = frozenset({"generic", "directlink", "noop", "recursive", "oauth"})

# Explicit domain preference when both yt-dlp and gallery-dl support a host.
ROUTE_PREFERENCE: dict[str, str] = {
    "tiktok.com": "ytdlp",
    "youtube.com": "ytdlp",
    "youtu.be": "ytdlp",
    "twitch.tv": "ytdlp",
    "vimeo.com": "ytdlp",
    "soundcloud.com": "ytdlp",
    "bandcamp.com": "ytdlp",
    "dailymotion.com": "ytdlp",
    "odysee.com": "ytdlp",
    "rumble.com": "ytdlp",
    "streamable.com": "ytdlp",
    "bilibili.com": "ytdlp",
    "twitter.com": "ytdlp",
    "x.com": "ytdlp",
    "reddit.com": "ytdlp",
    "instagram.com": "gallerydl",
    "pinterest.com": "gallerydl",
    "flickr.com": "gallerydl",
    "imgur.com": "gallerydl",
    "vsco.co": "gallerydl",
    "pixiv.net": "gallerydl",
    "deviantart.com": "gallerydl",
    "artstation.com": "gallerydl",
    "danbooru.donmai.us": "gallerydl",
    "gelbooru.com": "gallerydl",
    "e621.net": "gallerydl",
    "tumblr.com": "gallerydl",
    "bsky.app": "gallerydl",
}

# Hosts that are inherently audio-only (tracks, albums, podcasts, DJ mixes)
# so intake & UI can detect audio-only immediately without waiting for yt-dlp.
AUDIO_ONLY_HOSTS: frozenset[str] = frozenset({
    "anchor.fm",
    "audioboom.com",
    "audiomack.com",
    "bandcamp.com",
    "bandlab.com",
    "buzzsprout.com",
    "clyp.it",
    "fm4.orf.at",
    "hearthis.at",
    "ivoox.com",
    "jamendo.com",
    "m.soundcloud.com",
    "mixcloud.com",
    "nts.live",
    "on.soundcloud.com",
    "podbean.com",
    "podomatic.com",
    "radioparadise.com",
    "simplecast.com",
    "soundcloud.com",
    "spreaker.com",
    "transistor.fm",
    "tunein.com",
    "whyp.it",
})

# Extract literal domain tokens like `youtube\.com` or `bandcamp.com` from regexes.
_HOST_TOKEN_RE = re.compile(
    r"(?:^|[^a-zA-Z0-9_-])((?:[a-zA-Z0-9-]{1,63}(?:\\\.|\.))+(?:com|org|net|tv|io|co|me|be|jp|de|fr|uk|ru|ch|nl|it|es|se|pl|br|kr|cn|tw|in|au|ca|app|gg|sx|to|li|cc|fm|ly|sh|xyz|live|video|audio|music|media|art|moe|club|site|online|info|biz|pro|us|eu|nz|su|la|vc|ws|so|ai|dev|page|link|watch|stream|cloud|tube|porn|xxx|adult|cam|fun|icu|top|vip|work|world|zone|blog|news|press|space|store|tech|today|wiki|wtf|cat|cz|dk|fi|gr|hk|hu|id|ie|il|ir|is|kz|lt|lv|mx|my|no|pe|ph|pt|ro|rs|sa|sg|si|sk|th|tr|ua|vn|za|at|dj|ee|bg|hr|ar|cl|uy|ec|ve|band|radio|sound|im|am|st|nu|pw|tk|ml|ga|cf|gq|re|tf|wf|yt))(?![a-zA-Z0-9_-])",
    re.IGNORECASE,
)

# Hosts that are never standalone media/gallery targets (generic CDNs, shorteners, etc.)
_BLOCKLIST_HOSTS = frozenset({
    "example.com",
    "example.org",
    "example.net",
    "localhost",
    "w3.org",
    "schema.org",
    "googleapis.com",
    "gstatic.com",
    "cloudflare.com",
    "amazonaws.com",
    "bit.ly",
    "t.co",
    "tinyurl.com",
    "goo.gl",
    "ow.ly",
    "youtu.be.com",
    "co.at",
    "com.ec",
    "com.uy",
})


def _extract_hosts_from_regex(pattern: str) -> set[str]:
    hosts: set[str] = set()
    if not pattern:
        return hosts
    # Unescape regex-escaped dots before scanning
    cleaned = pattern.replace(r"\.", ".")
    for match in _HOST_TOKEN_RE.finditer(cleaned):
        raw = match.group(1).lower().strip(".-")
        if raw.startswith("www."):
            raw = raw[4:]
        if raw.startswith("m.") and raw.count(".") >= 2:
            raw = raw[2:]
        if len(raw) < 4 or ".." in raw or raw in _BLOCKLIST_HOSTS:
            continue
        # Reject regex fragments that slipped in
        if any(ch in raw for ch in ("(", ")", "[", "]", "?", "*", "+", "|", "^", "$", "\\")):
            continue
        hosts.add(raw)
    return hosts


def collect_ytdlp_hosts() -> list[str]:
    import yt_dlp

    hosts: set[str] = set()
    for ie in yt_dlp.extractor.gen_extractors():
        name = str(getattr(ie, "IE_NAME", "") or "")
        if name in _SKIP_YTDLP:
            continue
        valid_url = getattr(ie, "_VALID_URL", None)
        if isinstance(valid_url, str):
            hosts.update(_extract_hosts_from_regex(valid_url))
        elif isinstance(valid_url, (list, tuple)):
            for pat in valid_url:
                if isinstance(pat, str):
                    hosts.update(_extract_hosts_from_regex(pat))
    # Guarantee major hosts are always present even if their regex uses alternation
    hosts.update({
        "youtube.com", "youtu.be", "music.youtube.com", "vimeo.com",
        "soundcloud.com", "bandcamp.com", "twitch.tv", "tiktok.com",
        "dailymotion.com", "odysee.com", "rumble.com", "streamable.com",
        "bilibili.com", "b23.tv", "mixcloud.com", "ted.com", "loom.com",
        "nicovideo.jp", "twitter.com", "x.com", "reddit.com", "clyp.it", "whyp.it",
        "hearthis.at", "audiomack.com", "jamendo.com",
    })
    return sorted(hosts)


def collect_gallerydl_hosts() -> list[str]:
    try:
        from gallery_dl import extractor as gdl_extractor
    except ImportError:
        return sorted(k for k, v in ROUTE_PREFERENCE.items() if v == "gallerydl")

    hosts: set[str] = set()
    for cls in gdl_extractor.extractors():
        cat = str(getattr(cls, "category", "") or "").lower()
        if cat in _SKIP_GALLERYDL:
            continue
        pat = getattr(cls, "pattern", None)
        if isinstance(pat, str):
            hosts.update(_extract_hosts_from_regex(pat))
        elif hasattr(pat, "pattern"):
            hosts.update(_extract_hosts_from_regex(str(pat.pattern)))
    hosts.update({
        "instagram.com", "pinterest.com", "pin.it", "flickr.com", "imgur.com",
        "vsco.co", "pixiv.net", "deviantart.com", "artstation.com",
        "danbooru.donmai.us", "gelbooru.com", "e621.net", "tumblr.com",
        "bsky.app", "twitter.com", "x.com", "reddit.com",
    })
    return sorted(hosts)


def build_index() -> dict:
    return {
        "version": 1,
        "ytdlp_hosts": collect_ytdlp_hosts(),
        "gallerydl_hosts": collect_gallerydl_hosts(),
        "audio_hosts": sorted(AUDIO_ONLY_HOSTS),
        "route_preference": dict(sorted(ROUTE_PREFERENCE.items())),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build plugins/extractor_hosts.json")
    parser.add_argument("--output", type=Path, default=OUTPUT_PATH)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)

    data = build_index()
    text = json.dumps(data, indent=2, sort_keys=True) + "\n"
    if args.check:
        if not args.output.is_file() or args.output.read_text(encoding="utf-8") != text:
            print(f"ERROR: {args.output} is out of date", file=sys.stderr)
            return 1
        print(f"OK: {args.output} ({len(data['ytdlp_hosts'])} yt-dlp, {len(data['gallerydl_hosts'])} gallery-dl hosts)")
        return 0

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(text, encoding="utf-8", newline="\n")
    size_kb = args.output.stat().st_size / 1024.0
    print(
        f"Wrote {args.output} ({len(data['ytdlp_hosts'])} yt-dlp hosts, "
        f"{len(data['gallerydl_hosts'])} gallery-dl hosts, {size_kb:.1f} KB)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

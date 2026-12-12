"""Universal 6-class media content classifier & path/tag normalizer.

Classifies any yt-dlp, gallery-dl, RSS/podcast, or open-directory item into one
of 6 deterministic content classes and produces clean, Spotify Local Files /
Apple Music-ready metadata tags and folder/filename templates.
"""
from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass
from typing import Any

logger = logging.getLogger(__name__)

AUDIO_EXTRACTORS = frozenset({
    "soundcloud",
    "soundcloud:set",
    "soundcloud:user",
    "bandcamp",
    "bandcamp:album",
    "bandcamp:user",
    "mixcloud",
    "audiomack",
    "deezer",
    "jamendo",
    "hearthisat",
    "clyp",
    "whyp",
    "youtube:music",
})

PODCAST_EXTRACTORS = frozenset({
    "applepodcasts",
    "podbean",
    "anchor",
    "transistor",
    "simplecast",
    "buzzsprout",
    "spreaker",
    "libsyn",
    "rss",
    "podcast",
})

_MUSIC_NOISE_RE = re.compile(
    r"\s*[\(\[]\s*(?:official\s+(?:music\s+)?(?:video|audio|lyric\s+video|visualizer)|"
    r"lyrics?|audio|hd|4k|hq|mv|prod\.?\s+by\s+[^\]\)]+)\s*[\)\]]",
    re.IGNORECASE,
)


@dataclass
class MediaTagRecord:
    content_class: str
    decision_reason: str
    title: str
    artist: str = ""
    album_artist: str = ""
    album: str = ""
    track_number: int | None = None
    track_total: int | None = None
    disc_number: int | None = None
    disc_total: int | None = None
    release_year: int | None = None
    genre: str = ""
    comment: str = ""
    source_url: str = ""
    thumbnail_url: str = ""
    subfolder: str = ""
    filename_stem: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def sanitize_segment(text: str, fallback: str = "Unknown", max_len: int = 120) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", str(text or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned:
        return fallback
    return cleaned[:max_len].rstrip(" .") or fallback


def _extract_year(*candidates: Any) -> int | None:
    for val in candidates:
        if isinstance(val, int) and 1900 <= val <= 2100:
            return val
        if isinstance(val, str):
            m = re.search(r"\b(19\d{2}|20\d{2})\b", val)
            if m:
                return int(m.group(1))
    return None


def _parse_int(val: Any) -> int | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, int) and val > 0:
        return val
    if isinstance(val, str):
        m = re.match(r"^\s*(\d+)", val)
        if m and int(m.group(1)) > 0:
            return int(m.group(1))
    return None


def _clean_music_title_and_artist(raw_title: str, raw_artist: str) -> tuple[str, str]:
    """Normalize track title and artist for music classes without clobbering real names."""
    title = re.sub(r"\s+", " ", (raw_title or "").strip())
    artist = re.sub(r"\s+", " ", (raw_artist or "").strip())

    if " - " in title:
        left, right = title.split(" - ", 1)
        left_clean = left.strip()
        right_clean = right.strip()
        if artist and left_clean.lower() == artist.lower() and right_clean:
            title = right_clean
        elif not artist and left_clean and right_clean:
            artist = left_clean
            title = right_clean

    cleaned_title = _MUSIC_NOISE_RE.sub("", title).strip()
    if cleaned_title:
        title = cleaned_title
    return title or "Untitled", artist


def classify_media(
    info: dict[str, Any],
    *,
    track_metadata: dict[str, Any] | None = None,
    source_kind: str = "",
    has_video: bool | None = None,
    source_url: str = "",
) -> MediaTagRecord:
    """Classify media metadata into one of 6 deterministic content classes.

    Classes:
      1. image_gallery
      2. podcast_episode
      3. music_album
      4. music_track
      5. video_series
      6. video_single
    """
    tm = dict(track_metadata or {})
    extractor = str(info.get("extractor") or info.get("extractor_key") or tm.get("extractor") or "").lower()
    url = str(source_url or info.get("webpage_url") or info.get("original_url") or tm.get("source_url") or "")
    url_lower = url.lower()

    raw_title = str(
        info.get("track")
        or tm.get("title")
        or info.get("title")
        or "Untitled"
    ).strip()
    raw_artist = str(
        info.get("artist")
        or info.get("creator")
        or tm.get("artist")
        or info.get("uploader")
        or info.get("channel")
        or tm.get("album_artist")
        or ""
    ).strip()
    raw_album_artist = str(
        info.get("album_artist")
        or tm.get("album_artist")
        or raw_artist
        or info.get("uploader")
        or ""
    ).strip()
    raw_album = str(
        info.get("album")
        or tm.get("album")
        or info.get("playlist_title")
        or info.get("playlist")
        or ""
    ).strip()
    genre = str(info.get("genre") or tm.get("genre") or "").strip()
    year = _extract_year(
        info.get("release_year"),
        tm.get("release_year"),
        info.get("release_date"),
        info.get("upload_date"),
        info.get("timestamp"),
    )
    track_number = _parse_int(info.get("track_number") or tm.get("track_number") or info.get("playlist_index"))
    track_total = _parse_int(info.get("track_total") or tm.get("track_total") or info.get("n_entries") or info.get("playlist_count"))
    disc_number = _parse_int(info.get("disc_number") or tm.get("disc_number"))
    disc_total = _parse_int(info.get("disc_total") or tm.get("disc_total"))
    duration = info.get("duration") or tm.get("duration")
    thumbnail = str(info.get("thumbnail") or tm.get("thumbnail") or "")

    # Determine whether this item is audio-primary vs video-primary.
    ext_base = extractor.split(":", 1)[0]
    is_audio_extractor = (
        extractor in AUDIO_EXTRACTORS
        or ext_base in AUDIO_EXTRACTORS
        or "music.youtube.com" in url_lower
        or "soundcloud.com" in url_lower
        or "bandcamp.com" in url_lower
    )
    if has_video is None:
        vcodec = str(info.get("vcodec") or "").lower()
        if vcodec == "none" or is_audio_extractor:
            has_video = False
        elif vcodec and vcodec != "none":
            has_video = True
        else:
            has_video = not is_audio_extractor

    # 6-class deterministic cascade (every branch logs/records its exact reason).
    if source_kind == "gallery":
        content_class = "image_gallery"
        reason = "source_kind=gallery"
    elif (
        source_kind == "podcast"
        or extractor in PODCAST_EXTRACTORS
        or ext_base in PODCAST_EXTRACTORS
        or "podcast" in genre.lower()
        or (not has_video and isinstance(duration, (int, float)) and duration >= 1500 and "episode" in raw_title.lower())
    ):
        content_class = "podcast_episode"
        reason = f"podcast_signal(source_kind={source_kind!r},extractor={extractor!r},genre={genre!r})"
    elif (not has_video or is_audio_extractor) and (raw_album or (track_number and (track_total or 0) > 1)):
        content_class = "music_album"
        reason = f"audio_with_album(extractor={extractor!r},album={bool(raw_album)},track={track_number}/{track_total})"
    elif (not has_video or is_audio_extractor) or (info.get("track") and info.get("artist")):
        content_class = "music_track"
        reason = f"audio_primary(extractor={extractor!r},has_video={has_video})"
    elif info.get("series") or info.get("season_number") or info.get("episode_number") or (raw_album and (track_number or bool(tm.get("album")))):
        content_class = "video_series"
        reason = f"video_series(series={bool(info.get('series'))},album={bool(raw_album)},index={track_number})"
    else:
        content_class = "video_single"
        reason = f"video_default(extractor={extractor!r},has_video={has_video})"

    logger.info(
        "[MEDIA_CLASSIFY] class=%s reason=%s title=%r artist=%r album=%r",
        content_class, reason, raw_title[:60], raw_artist[:40], raw_album[:40],
    )

    if content_class in {"music_album", "music_track"}:
        title, artist = _clean_music_title_and_artist(raw_title, raw_artist)
        album_artist = raw_album_artist or artist
    else:
        title = raw_title or "Untitled"
        artist = raw_artist
        album_artist = raw_album_artist or artist

    # Build deterministic subfolder & filename stem templates.
    safe_title = sanitize_segment(title, fallback="Untitled")
    safe_artist = sanitize_segment(artist or album_artist, fallback="")
    safe_album_artist = sanitize_segment(album_artist or artist, fallback="")
    safe_album = sanitize_segment(raw_album, fallback="")

    subfolder = ""
    filename_stem = safe_title
    if content_class == "music_album":
        album_dir = f"{year} - {safe_album}" if (year and safe_album) else (safe_album or "Album")
        subfolder = f"{safe_album_artist}/{album_dir}" if safe_album_artist else album_dir
        filename_stem = f"{track_number:02d} - {safe_title}" if track_number else safe_title
    elif content_class == "music_track":
        has_explicit_artist = bool(info.get("artist") or tm.get("artist") or is_audio_extractor)
        subfolder = safe_artist if has_explicit_artist else ""
        filename_stem = f"{safe_artist} - {safe_title}" if (has_explicit_artist and safe_artist) else safe_title
    elif content_class == "podcast_episode":
        subfolder = f"{safe_album_artist}/{safe_album}" if (safe_album_artist and safe_album) else (safe_album or safe_album_artist)
        filename_stem = f"{track_number:02d} - {safe_title}" if track_number else safe_title
    elif content_class == "video_series":
        subfolder = f"{safe_album_artist}/{safe_album}" if (safe_album_artist and safe_album) else (safe_album or safe_album_artist)
        filename_stem = f"{track_number:02d} - {safe_title}" if track_number else safe_title
    elif content_class == "image_gallery":
        subfolder = f"{safe_album_artist}/{safe_album}" if (safe_album_artist and safe_album) else (safe_album or safe_album_artist)
        filename_stem = safe_title

    return MediaTagRecord(
        content_class=content_class,
        decision_reason=reason,
        title=title,
        artist=artist,
        album_artist=album_artist,
        album=raw_album,
        track_number=track_number,
        track_total=track_total,
        disc_number=disc_number,
        disc_total=disc_total,
        release_year=year,
        genre=genre,
        comment=f"Downloaded from {url}" if url else "",
        source_url=url,
        thumbnail_url=thumbnail,
        subfolder=subfolder,
        filename_stem=filename_stem,
    )

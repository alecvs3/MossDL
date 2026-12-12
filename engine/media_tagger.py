"""Spotify Local Files & Apple Music-ready metadata + cover-art tagger.

Uses `mutagen` (pure Python) for native in-place container tagging:
- MP3: ID3v2.3 (`v2_version=3`) + UTF-16 (`encoding=1`) + TPE2 + TRCK ("n/total")
       + TYER + APIC(type=3, baseline sRGB JPEG) — 100% Spotify & Apple Music compatible.
- M4A / MP4 / M4V / MOV: MP4 atoms (©nam, ©ART, aART, ©alb, trkn, disk, ©day, ©gen,
       covr, stik=1 music / stik=2 + pcst=1 podcast / stik=10 video).
- FLAC: Vorbis comments + Picture block (type=3 front cover).
- Opus / OGG: Vorbis comments + base64 METADATA_BLOCK_PICTURE.
- MKV: optional FFmpeg `-attach cover.jpg` remux.
"""
from __future__ import annotations

import base64
import io
import logging
from pathlib import Path
from typing import Any, Callable

from .media_classifier import MediaTagRecord
from .platform import run_subprocess

logger = logging.getLogger(__name__)


def normalize_cover_art(
    raw_bytes: bytes,
    *,
    square_crop: bool = True,
    max_dim: int = 1200,
    max_bytes: int = 480_000,
) -> bytes | None:
    """Convert arbitrary image bytes to baseline sRGB JPEG ready for ID3/MP4/FLAC."""
    if not raw_bytes:
        return None
    try:
        from PIL import Image
    except ImportError:
        logger.warning("[MEDIA_TAGGER] Pillow unavailable; skipping cover art normalization")
        return None

    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                bg = Image.new("RGB", img.size, (0, 0, 0))
                rgba = img.convert("RGBA")
                bg.paste(rgba, mask=rgba.split()[-1])
                img = bg
            elif img.mode != "RGB":
                img = img.convert("RGB")

            w, h = img.size
            if square_crop and w != h and min(w, h) > 0:
                side = min(w, h)
                left = (w - side) // 2
                top = (h - side) // 2
                img = img.crop((left, top, left + side, top + side))
                w, h = img.size

            if max(w, h) > max_dim:
                img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)

            for quality in (90, 84, 78, 72):
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=quality, progressive=False, optimize=True)
                data = buf.getvalue()
                if len(data) <= max_bytes or quality == 72:
                    return data
    except Exception as exc:
        logger.warning("[MEDIA_TAGGER] cover art normalization failed: %s", exc)
    return None


def fetch_and_cache_cover(
    thumbnail_url: str,
    dest_dir: Path,
    *,
    content_class: str,
    http_get: Callable[[str], bytes | None] | None = None,
) -> bytes | None:
    """Fetch, normalize, and cache album/series cover art once per destination folder."""
    is_square = content_class in {"music_album", "music_track", "podcast_episode"}
    sidecar_name = "cover.jpg" if is_square else "poster.jpg"
    sidecar_path = dest_dir / sidecar_name

    # Reuse existing album/series cover art in the same folder to avoid redundant fetches.
    if content_class in {"music_album", "podcast_episode", "video_series"} and sidecar_path.is_file():
        try:
            existing = sidecar_path.read_bytes()
            if existing:
                return existing
        except OSError:
            pass

    if not thumbnail_url:
        return None

    raw: bytes | None = None
    try:
        if http_get is not None:
            raw = http_get(thumbnail_url)
        else:
            import urllib.request
            from . import route_http

            req = urllib.request.Request(
                thumbnail_url,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) MossDL/1.0"},
            )
            with route_http.urlopen(req, timeout=8) as resp:
                raw = resp.read(8 * 1024 * 1024)
    except Exception as exc:
        logger.info("[MEDIA_TAGGER] thumbnail fetch skipped (%s): %s", thumbnail_url[:80], exc)
        return None

    normalized = normalize_cover_art(raw or b"", square_crop=is_square)
    if normalized and content_class in {"music_album", "podcast_episode", "video_series"}:
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
            sidecar_path.write_bytes(normalized)
        except OSError as exc:
            logger.debug("[MEDIA_TAGGER] could not write sidecar %s: %s", sidecar_path, exc)
    return normalized


def _tag_mp3(path: Path, tags: MediaTagRecord, cover_bytes: bytes | None) -> bool:
    from mutagen.id3 import (
        APIC,
        COMM,
        ID3,
        ID3NoHeaderError,
        TALB,
        TCON,
        TDRC,
        TIT2,
        TPE1,
        TPE2,
        TPOS,
        TRCK,
        WOAS,
    )

    try:
        audio = ID3(str(path))
    except ID3NoHeaderError:
        audio = ID3()

    # UTF-16 (encoding=1) + ID3v2.3 (v2_version=3) is the gold standard for
    # Spotify Local Files, Apple Music, and Windows Explorer.
    enc = 1
    if tags.title:
        audio.setall("TIT2", [TIT2(encoding=enc, text=[tags.title])])
    if tags.artist:
        audio.setall("TPE1", [TPE1(encoding=enc, text=[tags.artist])])
    if tags.album_artist or tags.artist:
        audio.setall("TPE2", [TPE2(encoding=enc, text=[tags.album_artist or tags.artist])])
    if tags.album:
        audio.setall("TALB", [TALB(encoding=enc, text=[tags.album])])
    if tags.track_number:
        trck = f"{tags.track_number}/{tags.track_total}" if tags.track_total else str(tags.track_number)
        audio.setall("TRCK", [TRCK(encoding=enc, text=[trck])])
    if tags.disc_number:
        tpos = f"{tags.disc_number}/{tags.disc_total}" if tags.disc_total else str(tags.disc_number)
        audio.setall("TPOS", [TPOS(encoding=enc, text=[tpos])])
    if tags.release_year:
        # Mutagen converts TDRC -> TYER on disk when saving with v2_version=3.
        audio.setall("TDRC", [TDRC(encoding=enc, text=[str(tags.release_year)])])
    if tags.genre:
        audio.setall("TCON", [TCON(encoding=enc, text=[tags.genre])])
    if tags.comment:
        audio.setall("COMM", [COMM(encoding=enc, lang="eng", desc="", text=[tags.comment])])
    if tags.source_url:
        audio.setall("WOAS", [WOAS(url=tags.source_url)])
    if cover_bytes:
        audio.delall("APIC")
        audio.add(
            APIC(
                encoding=3,
                mime="image/jpeg",
                type=3,  # Front Cover
                desc="Cover",
                data=cover_bytes,
            )
        )
    audio.update_to_v23()
    audio.save(str(path), v2_version=3)
    return True


def _tag_mp4(path: Path, tags: MediaTagRecord, cover_bytes: bytes | None) -> bool:
    from mutagen.mp4 import MP4, MP4Cover

    audio = MP4(str(path))
    if tags.title:
        audio["\xa9nam"] = [tags.title]
    if tags.artist:
        audio["\xa9ART"] = [tags.artist]
    if tags.album_artist or tags.artist:
        audio["aART"] = [tags.album_artist or tags.artist]
    if tags.album:
        audio["\xa9alb"] = [tags.album]
    if tags.track_number:
        audio["trkn"] = [(tags.track_number, tags.track_total or 0)]
    if tags.disc_number:
        audio["disk"] = [(tags.disc_number, tags.disc_total or 0)]
    if tags.release_year:
        audio["\xa9day"] = [str(tags.release_year)]
    if tags.genre:
        audio["\xa9gen"] = [tags.genre]
    if tags.comment:
        audio["\xa9cmt"] = [tags.comment]

    # Apple Music / iTunes media kind atom (stik)
    if tags.content_class in {"music_album", "music_track"}:
        audio["stik"] = [1]
    elif tags.content_class == "podcast_episode":
        audio["stik"] = [2]
        audio["pcst"] = True
    elif tags.content_class in {"video_series", "video_single"}:
        audio["stik"] = [10]

    if cover_bytes:
        audio["covr"] = [MP4Cover(cover_bytes, imageformat=MP4Cover.FORMAT_JPEG)]
    audio.save()
    return True


def _build_flac_picture(cover_bytes: bytes):
    from mutagen.flac import Picture

    pic = Picture()
    pic.type = 3  # Front Cover
    pic.mime = "image/jpeg"
    pic.desc = "Cover"
    pic.data = cover_bytes
    try:
        from PIL import Image

        with Image.open(io.BytesIO(cover_bytes)) as img:
            pic.width, pic.height = img.size
            pic.depth = 24
    except Exception:
        pass
    return pic


def _apply_vorbis_tags(audio: Any, tags: MediaTagRecord) -> None:
    if tags.title:
        audio["TITLE"] = [tags.title]
    if tags.artist:
        audio["ARTIST"] = [tags.artist]
    if tags.album_artist or tags.artist:
        audio["ALBUMARTIST"] = [tags.album_artist or tags.artist]
    if tags.album:
        audio["ALBUM"] = [tags.album]
    if tags.track_number:
        audio["TRACKNUMBER"] = [str(tags.track_number)]
    if tags.track_total:
        audio["TRACKTOTAL"] = [str(tags.track_total)]
    if tags.disc_number:
        audio["DISCNUMBER"] = [str(tags.disc_number)]
    if tags.release_year:
        audio["DATE"] = [str(tags.release_year)]
    if tags.genre:
        audio["GENRE"] = [tags.genre]
    if tags.comment:
        audio["COMMENT"] = [tags.comment]


def _tag_flac(path: Path, tags: MediaTagRecord, cover_bytes: bytes | None) -> bool:
    from mutagen.flac import FLAC

    audio = FLAC(str(path))
    _apply_vorbis_tags(audio, tags)
    if cover_bytes:
        audio.clear_pictures()
        audio.add_picture(_build_flac_picture(cover_bytes))
    audio.save()
    return True


def _tag_ogg_opus(path: Path, tags: MediaTagRecord, cover_bytes: bytes | None) -> bool:
    suffix = path.suffix.lower()
    if suffix == ".opus":
        from mutagen.oggopus import OggOpus
        audio = OggOpus(str(path))
    else:
        from mutagen.oggvorbis import OggVorbis
        audio = OggVorbis(str(path))
    _apply_vorbis_tags(audio, tags)
    if cover_bytes:
        pic = _build_flac_picture(cover_bytes)
        audio["METADATA_BLOCK_PICTURE"] = [base64.b64encode(pic.write()).decode("ascii")]
    audio.save()
    return True


def _tag_mkv(path: Path, tags: MediaTagRecord, cover_bytes: bytes | None, ffmpeg_path: str | None) -> bool:
    if not ffmpeg_path:
        return False
    tmp_out = path.with_name(f".{path.stem}.tagging{path.suffix}")
    tmp_cover: Path | None = None
    try:
        cmd = [ffmpeg_path, "-nostdin", "-y", "-hide_banner", "-loglevel", "error", "-i", str(path), "-c", "copy"]
        if tags.title:
            cmd.extend(["-metadata", f"title={tags.title}"])
        if tags.artist:
            cmd.extend(["-metadata", f"artist={tags.artist}"])
        if tags.album:
            cmd.extend(["-metadata", f"album={tags.album}"])
        if cover_bytes:
            tmp_cover = path.with_name(f".{path.stem}.cover.jpg")
            tmp_cover.write_bytes(cover_bytes)
            cmd.extend([
                "-attach", str(tmp_cover),
                "-metadata:s:t", "mimetype=image/jpeg",
                "-metadata:s:t", "filename=cover.jpg",
            ])
        cmd.append(str(tmp_out))
        proc = run_subprocess(cmd, capture_output=True, text=True, timeout=180)
        if proc.returncode == 0 and tmp_out.is_file() and tmp_out.stat().st_size > 0:
            tmp_out.replace(path)
            return True
    finally:
        if tmp_cover and tmp_cover.exists():
            try:
                tmp_cover.unlink()
            except OSError:
                pass
        if tmp_out.exists():
            try:
                tmp_out.unlink()
            except OSError:
                pass
    return False


def tag_media_file(
    path: Path,
    tags: MediaTagRecord,
    *,
    cover_bytes: bytes | None = None,
    ffmpeg_path: str | None = None,
) -> bool:
    """Apply container-appropriate metadata + cover art tags in-place."""
    if not path.is_file():
        logger.info("[MEDIA_TAGGER] skipped missing file %s", path)
        return False
    suffix = path.suffix.lower()
    try:
        if suffix == ".mp3":
            ok = _tag_mp3(path, tags, cover_bytes)
        elif suffix in {".m4a", ".mp4", ".m4v", ".mov"}:
            ok = _tag_mp4(path, tags, cover_bytes)
        elif suffix == ".flac":
            ok = _tag_flac(path, tags, cover_bytes)
        elif suffix in {".opus", ".ogg"}:
            ok = _tag_ogg_opus(path, tags, cover_bytes)
        elif suffix == ".mkv":
            ok = _tag_mkv(path, tags, cover_bytes, ffmpeg_path)
        else:
            logger.info("[MEDIA_TAGGER] unsupported container %s for %s", suffix, path.name)
            return False
        if ok:
            logger.info(
                "[MEDIA_TAGGER] tagged %s class=%s cover=%s",
                path.name, tags.content_class, bool(cover_bytes),
            )
        return ok
    except Exception as exc:
        logger.warning("[MEDIA_TAGGER] tagging failed for %s: %s", path.name, exc)
        return False

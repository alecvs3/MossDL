"""Media tool discovery, capability reporting, and FFmpeg mux/transcode helpers."""

from __future__ import annotations

import datetime
import importlib.metadata
import importlib.util
import logging
import os
import re
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any

from .platform import run_subprocess
from .route_http import RouteUnavailable

DEFAULT_MEDIA_SETTINGS: dict[str, Any] = {
    "mediaMode": "video_audio",
    "mediaMaxResolution": "best",
    "mediaContainer": "auto",
    "mediaAudioFormat": "best",
    "mediaAudioBitrate": "192",
    "mediaSubtitles": "off",
    "mediaSubtitleLang": "en",
    "mediaEmbedMetadata": True,
    "mediaSkipSponsors": False,
    "mediaPlaylist": "single",
    "mediaFfmpegPath": "",
    "mediaCookiesBrowser": "",
}

_VALID_MODES = frozenset({"video_audio", "audio_only", "video_only"})
_VALID_RESOLUTIONS = frozenset({"best", "2160", "1440", "1080", "720", "480", "360"})
_VALID_CONTAINERS = frozenset({"auto", "mp4", "mkv", "webm"})
_VALID_AUDIO_FORMATS = frozenset({"best", "mp3", "m4a", "flac", "opus"})
_VALID_AUDIO_BITRATES = frozenset({"320", "192", "128"})
_VALID_SUBTITLES = frozenset({"off", "embed", "sidecar"})
_VALID_PLAYLISTS = frozenset({"single", "all"})
_VALID_BROWSERS = frozenset({"", "chrome", "edge", "firefox", "brave"})


def normalize_media_options(raw: dict[str, Any] | None, defaults: dict[str, Any] | None = None) -> dict[str, Any]:
    """Merge per-task overrides with global defaults and coerce to valid values."""
    base = {**DEFAULT_MEDIA_SETTINGS, **(defaults or {})}
    if isinstance(raw, dict):
        for k, v in raw.items():
            if k in base and v is not None:
                base[k] = v

    mode = str(base.get("mediaMode") or "video_audio")
    if mode not in _VALID_MODES:
        mode = "video_audio"
    res = str(base.get("mediaMaxResolution") or "best")
    if res not in _VALID_RESOLUTIONS:
        res = "best"
    container = str(base.get("mediaContainer") or "auto")
    if container not in _VALID_CONTAINERS:
        container = "auto"
    audio_fmt = str(base.get("mediaAudioFormat") or "best")
    if audio_fmt not in _VALID_AUDIO_FORMATS:
        audio_fmt = "best"
    bitrate = str(base.get("mediaAudioBitrate") or "192")
    if bitrate not in _VALID_AUDIO_BITRATES:
        bitrate = "192"
    subs = str(base.get("mediaSubtitles") or "off")
    if subs not in _VALID_SUBTITLES:
        subs = "off"
    playlist = str(base.get("mediaPlaylist") or "single")
    if playlist not in _VALID_PLAYLISTS:
        playlist = "single"
    browser = str(base.get("mediaCookiesBrowser") or "").strip().lower()
    if browser not in _VALID_BROWSERS:
        browser = ""

    result: dict[str, Any] = {
        "mediaMode": mode,
        "mediaMaxResolution": res,
        "mediaContainer": container,
        "mediaAudioFormat": audio_fmt,
        "mediaAudioBitrate": bitrate,
        "mediaSubtitles": subs,
        "mediaSubtitleLang": str(base.get("mediaSubtitleLang") or "en").strip() or "en",
        "mediaEmbedMetadata": bool(base.get("mediaEmbedMetadata", True)),
        "mediaSkipSponsors": bool(base.get("mediaSkipSponsors", False)),
        "mediaPlaylist": playlist,
        "mediaFfmpegPath": str(base.get("mediaFfmpegPath") or "").strip(),
        "mediaCookiesBrowser": browser,
    }
    if isinstance(raw, dict):
        raw_tm = raw.get("trackMetadata")
        if isinstance(raw_tm, dict) and raw_tm:
            # Preserve per-track collection metadata (album, artist, track_number, etc.)
            # across engine intake normalization so albums/playlists classify and nest into subfolders.
            result["trackMetadata"] = {
                str(k): v
                for k, v in raw_tm.items()
                if v is None or isinstance(v, (str, int, float, bool))
            }
        raw_fmt = raw.get("mediaFormatId")
        if isinstance(raw_fmt, str) and raw_fmt.strip():
            result["mediaFormatId"] = raw_fmt.strip()
    return result


def _ffmpeg_candidates(custom_path: str):
    name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    if raw := custom_path.strip().strip('"'):
        custom = Path(raw).expanduser()
        yield custom / name if custom.is_dir() else custom
    if root := os.environ.get("MOSSDL_MEDIA_DIR"):
        yield Path(root) / name
    # Skip empty and relative PATH entries. Never probe the launch directory implicitly.
    for entry in os.get_exec_path():
        folder = Path(entry.strip('"'))
        if folder.is_absolute():
            yield folder / name
    if os.name == "nt":
        if local := os.environ.get("LOCALAPPDATA"):
            yield Path(local) / "Microsoft/WinGet/Links" / name
        if home := os.environ.get("USERPROFILE"):
            yield Path(home) / "scoop/shims" / name
        yield Path(os.environ.get("ProgramData", "C:/ProgramData")) / "chocolatey/bin" / name
        yield Path("C:/ffmpeg/bin") / name
        for key in ("ProgramFiles", "ProgramFiles(x86)"):
            if base := os.environ.get(key):
                yield Path(base) / "FFmpeg/bin" / name
    else:
        for folder in ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/opt/local/bin"):
            yield Path(folder) / name


@lru_cache(maxsize=16)
def _verified_version(path: str, _mtime_ns: int, _size: int) -> str:
    # Cache successes only. A repaired shim should work on the next check.
    version = ffmpeg_version(path)
    if not version:
        raise ValueError("FFmpeg version check failed")
    return version


def _discover_ffmpeg(custom_path: str) -> tuple[str | None, str | None]:
    seen = set()
    for candidate in _ffmpeg_candidates(custom_path):
        try:
            if candidate not in seen and candidate.is_file():
                seen.add(candidate)
                path = candidate.resolve(strict=True)
                stat = path.stat()
                return str(path), _verified_version(str(path), stat.st_mtime_ns, stat.st_size)
        except (OSError, ValueError, RuntimeError) as exc:
            logging.getLogger(__name__).warning("FFmpeg candidate rejected: %s (%s)", candidate, exc,
                                                extra={"candidate": str(candidate), "reason": str(exc)})
    return None, None


def find_ffmpeg(custom_path: str = "") -> str | None:
    return _discover_ffmpeg(custom_path)[0]


def ffmpeg_version(ffmpeg_path: str) -> str | None:
    try:
        proc = run_subprocess(
            [ffmpeg_path, "-version"],
            host_env=True,
            capture_output=True,
            text=True, errors="replace",
            timeout=5,
        )
        first = (proc.stdout or "").splitlines()[:1]
        if first and proc.returncode == 0:
            m = re.search(r"ffmpeg version\s+([^\s]+)", first[0], re.I)
            return m.group(1) if m else None
    except (OSError, subprocess.SubprocessError) as exc:
        logging.getLogger(__name__).warning("FFmpeg probe failed: %s", exc)
    return None


def ytdlp_version() -> str | None:
    if importlib.util.find_spec("yt_dlp") is None:
        return None
    try:
        return str(importlib.metadata.version("yt-dlp") or "") or None
    except Exception:
        try:
            import yt_dlp.version
            return str(getattr(yt_dlp.version, "__version__", "") or "") or None
        except Exception:
            return None


def _ytdlp_age_days(version_str: str | None) -> int | None:
    if not version_str:
        return None
    m = re.match(r"^(\d{4})\.(\d{1,2})\.(\d{1,2})", version_str.strip())
    if not m:
        return None
    try:
        rel_date = datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        return max(0, (datetime.date.today() - rel_date).days)
    except ValueError:
        return None


def media_capabilities(custom_ffmpeg_path: str = "") -> dict[str, Any]:
    """Return local media capabilities without touching the network."""
    yt_ver = ytdlp_version()
    yt_age = _ytdlp_age_days(yt_ver)
    ff_path, ff_ver = _discover_ffmpeg(custom_ffmpeg_path)
    has_ff = bool(ff_path)
    return {
        "gallery_dl_available": importlib.util.find_spec("gallery_dl") is not None,
        "ytdlp_available": yt_ver is not None,
        "ytdlp_version": yt_ver,
        "ytdlp_age_days": yt_age,
        "ytdlp_stale": bool(yt_age is not None and yt_age > 60),
        "ffmpeg_available": has_ff,
        "ffmpeg_path": ff_path,
        "ffmpeg_version": ff_ver,
        "supports_dash_mux": has_ff,
        "supports_audio_convert": has_ff,
        "supports_embed": has_ff,
    }


def _sanitize_filename(title: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", title or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return (cleaned[:160].rstrip(" .") if cleaned else "media_download")


def run_media_postprocess(
    track_paths: list[Path],
    output_path: Path,
    spec: dict[str, Any],
    ffmpeg_path: str,
) -> Path:
    """Mux DASH tracks, remux container, or transcode audio via FFmpeg atomically."""
    output_path = output_path.resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = output_path.with_name(f".{output_path.stem}.muxing{output_path.suffix}")

    action = str(spec.get("action") or "mux")
    container = str(spec.get("container") or output_path.suffix.lstrip(".")).lower()
    embed_meta = bool(spec.get("embed_metadata", True))
    title = str(spec.get("title") or "").strip()
    uploader = str(spec.get("uploader") or "").strip()

    cmd: list[str] = [ffmpeg_path, "-nostdin", "-y", "-hide_banner", "-loglevel", "error"]
    for p in track_paths:
        cmd.extend(["-i", str(p)])

    if action == "audio_convert":
        audio_fmt = str(spec.get("audio_format") or "mp3").lower()
        bitrate = f"{spec.get('audio_bitrate') or '192'}k"
        cmd.append("-vn")
        if audio_fmt == "mp3":
            cmd.extend(["-c:a", "libmp3lame", "-b:a", bitrate])
        elif audio_fmt == "m4a":
            cmd.extend(["-c:a", "aac", "-b:a", bitrate])
        elif audio_fmt == "flac":
            cmd.extend(["-c:a", "flac"])
        elif audio_fmt == "opus":
            cmd.extend(["-c:a", "libopus", "-b:a", bitrate])
        else:
            cmd.extend(["-c:a", "copy"])
    else:
        # Mux video + audio (or remux single track) with zero video re-encoding.
        if len(track_paths) >= 2:
            cmd.extend(["-map", "0:v:0", "-map", "1:a:0"])
        acodec = str(spec.get("acodec") or "").lower()
        vcodec = str(spec.get("vcodec") or "").lower()
        if container == "mp4" and acodec and not any(k in acodec for k in ("mp4a", "aac", "mp3", "alac")):
            # Opus/Vorbis inside MP4 fails in Windows/QuickTime; transcode audio only to AAC.
            cmd.extend(["-c:v", "copy", "-c:a", "aac", "-b:a", "192k"])
        elif container == "webm" and (
            (vcodec and not any(k in vcodec for k in ("vp8", "vp9", "av01")))
            or (acodec and not any(k in acodec for k in ("opus", "vorbis")))
        ):
            cmd.extend(["-c:v", "copy", "-c:a", "libopus", "-b:a", "192k"])
        else:
            cmd.extend(["-c", "copy"])
        if container == "mp4":
            cmd.extend(["-movflags", "+faststart"])

    if embed_meta:
        if title:
            cmd.extend(["-metadata", f"title={title}"])
        if uploader:
            cmd.extend(["-metadata", f"artist={uploader}"])

    cmd.append(str(tmp_out))

    try:
        run_subprocess(
            cmd,
            host_env=True,
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        if tmp_out.exists():
            try:
                tmp_out.unlink()
            except OSError:
                pass
        stderr = (exc.stderr or "").strip()
        raise RuntimeError(f"FFmpeg {action} failed: {stderr or exc}") from exc

    os.replace(tmp_out, output_path)
    for p in track_paths:
        if p.resolve() != output_path and p.exists():
            try:
                p.unlink()
            except OSError:
                pass
    return output_path


def run_hls_download(
    spec: dict[str, Any],
    output_path: Path,
    ffmpeg_path: str,
    proxy: str | None = None,
) -> Path:
    """Download and remux/convert an HLS (m3u8) stream via FFmpeg atomically."""
    if proxy and not proxy.startswith(("http://", "https://")):
        raise RouteUnavailable("FFmpeg cannot use a SOCKS or tunnel route, so this stream was not downloaded directly")
    output_path = output_path.resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = output_path.with_name(f".{output_path.stem}.hls{output_path.suffix}")

    m3u8_url = str(spec.get("url") or "").strip()
    if not m3u8_url:
        raise RuntimeError("HLS stream URL is missing")
    headers = spec.get("headers") if isinstance(spec.get("headers"), dict) else {}
    action = str(spec.get("action") or "hls_copy")
    container = str(spec.get("container") or output_path.suffix.lstrip(".")).lower()
    embed_meta = bool(spec.get("embed_metadata", True))
    title = str(spec.get("title") or "").strip()
    uploader = str(spec.get("uploader") or "").strip()

    cmd: list[str] = [ffmpeg_path, "-nostdin", "-y", "-hide_banner", "-loglevel", "error"]
    if headers:
        hdr_blob = "".join(f"{k}: {v}\r\n" for k, v in headers.items() if k and v)
        if hdr_blob:
            cmd.extend(["-headers", hdr_blob])
    if proxy:
        cmd.extend(["-http_proxy", proxy])
    cmd.extend(["-i", m3u8_url])

    if action == "audio_convert":
        audio_fmt = str(spec.get("audio_format") or "mp3").lower()
        bitrate = f"{spec.get('audio_bitrate') or '192'}k"
        cmd.append("-vn")
        if audio_fmt == "mp3":
            cmd.extend(["-c:a", "libmp3lame", "-b:a", bitrate])
        elif audio_fmt == "m4a":
            cmd.extend(["-c:a", "aac", "-b:a", bitrate])
        elif audio_fmt == "flac":
            cmd.extend(["-c:a", "flac"])
        elif audio_fmt == "opus":
            cmd.extend(["-c:a", "libopus", "-b:a", bitrate])
        else:
            cmd.extend(["-c:a", "copy"])
    else:
        cmd.extend(["-c", "copy"])
        if container in ("mp4", "m4a"):
            cmd.extend(["-bsf:a", "aac_adtstoasc", "-movflags", "+faststart"])

    if embed_meta:
        if title:
            cmd.extend(["-metadata", f"title={title}"])
        if uploader:
            cmd.extend(["-metadata", f"artist={uploader}"])

    cmd.append(str(tmp_out))

    try:
        run_subprocess(cmd, host_env=True, check=True, capture_output=True, text=True)
    except subprocess.CalledProcessError as exc:
        if tmp_out.exists():
            try:
                tmp_out.unlink()
            except OSError:
                pass
        stderr = (exc.stderr or "").strip()
        raise RuntimeError(f"FFmpeg HLS download failed: {stderr or exc}") from exc

    os.replace(tmp_out, output_path)
    return output_path

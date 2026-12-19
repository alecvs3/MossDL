"""Media helper lifecycle & yt-dlp argument helpers (metered check, rollback, clipping, cover art)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

_STALE_EXTRACTOR_PATTERNS = (
    "unable to extract",
    "unsupported url",
    "sign in to confirm you're not a bot",
    "http error 403",
    "signature extraction failed",
    "n challenge",
    "no such option: --no-exec",
)


def is_stale_extractor_error(message: str) -> bool:
    """Return True when an error usually indicates an outdated `yt-dlp` / `gallery-dl`."""
    low = (message or "").lower()
    return any(pat in low for pat in _STALE_EXTRACTOR_PATTERNS)


def is_metered_connection() -> bool:
    """Best-effort OS metered-connection check (never fails startup)."""
    if os.name == "nt":
        try:
            out = subprocess.check_output(
                ["powershell", "-NoProfile", "-Command",
                 "$p=[Windows.Networking.Connectivity.NetworkInformation,Windows.Networking.Connectivity,ContentType=WindowsRuntime]::GetInternetConnectionProfile();"
                 "if($p){$c=$p.GetConnectionCost().NetworkCostType;if($c -eq 'Fixed' -or $c -eq 'Variable'){'METERED'}else{'FREE'}}"],
                timeout=3,
                stderr=subprocess.DEVNULL,
                creationflags=0x08000000,  # CREATE_NO_WINDOW
            ).decode("utf-8", errors="ignore").strip().upper()
            return out == "METERED"
        except Exception:
            return False
    return False


def swap_helper_with_backup(active: Path, candidate: Path) -> Path:
    """Atomically install `candidate` at `active`, keeping the prior version at `<active>.prev`."""
    prev = active.with_name(active.name + ".prev")
    if active.exists():
        if prev.exists():
            if prev.is_dir():
                shutil.rmtree(prev)
            else:
                prev.unlink()
        os.replace(active, prev)
    os.replace(candidate, active)
    return prev


def rollback_helper_from_backup(active: Path) -> bool:
    """Restore `<active>.prev` back into `active` if available."""
    prev = active.with_name(active.name + ".prev")
    if not prev.exists():
        return False
    if active.exists():
        if active.is_dir():
            shutil.rmtree(active)
        else:
            active.unlink()
    os.replace(prev, active)
    return True


def parse_timestamp_seconds(raw: str) -> float | None:
    """Parse `SS`, `MM:SS`, or `HH:MM:SS` into non-negative seconds."""
    text = (raw or "").strip()
    if not re.fullmatch(r"\d+(?::[0-5]?\d){0,2}", text):
        return None
    parts = [int(p) for p in text.split(":")]
    total = 0
    for p in parts:
        total = total * 60 + p
    return float(total)


def build_clip_args(start: str, end: str, *, exact: bool = False) -> list[str]:
    """Build `yt-dlp` `--download-sections` args for downloading only part of a video/audio."""
    s = parse_timestamp_seconds(start)
    e = parse_timestamp_seconds(end)
    if s is None or e is None or e <= s:
        raise ValueError("clip end time must be greater than start time (SS, MM:SS, or HH:MM:SS)")
    args = ["--download-sections", f"*{start.strip()}-{end.strip()}"]
    if exact:
        args.append("--force-keyframes-at-cuts")
    return args


def build_cover_art_args(ffmpeg: str, audio_path: Path, cover_path: Path, output_path: Path) -> list[str] | None:
    """Build FFmpeg stream-copy command to embed thumbnail art (MP3/M4A/FLAC only; skips WebM)."""
    ext = audio_path.suffix.lower()
    if ext == ".webm":
        return None
    if ext == ".mp3":
        return [
            ffmpeg, "-nostdin", "-y", "-i", str(audio_path), "-i", str(cover_path),
            "-map", "0:a", "-map", "1:v", "-c", "copy", "-id3v2_version", "3",
            "-metadata:s:v", "title=Album cover", "-metadata:s:v", "comment=Cover (front)",
            str(output_path),
        ]
    if ext in {".m4a", ".mp4", ".flac"}:
        return [
            ffmpeg, "-nostdin", "-y", "-i", str(audio_path), "-i", str(cover_path),
            "-map", "0:a", "-map", "1:v", "-c", "copy", "-disposition:v:0", "attached_pic",
            str(output_path),
        ]
    return None

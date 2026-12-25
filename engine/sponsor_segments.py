"""Cutting sponsor segments out of YouTube videos, using yt-dlp's SponsorBlock lookup."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from . import route_http
from .platform import run_subprocess
from .telemetry import telemetry_bus

CATEGORIES = ("sponsor",)


def _warn(message: str, **context: Any) -> None:
    telemetry_bus.record(level="WARN", subsystem="engine:media", message=message, context=context, tier="engine")


def sponsor_ranges(info: dict[str, Any]) -> list[list[float]]:
    """Sorted, merged [start, end] seconds to cut. Empty when there are none or the lookup fails.

    SponsorBlock receives only the first four characters of the video ID's hash.
    """
    if info.get("extractor_key") != "Youtube" or not info.get("duration"):
        return []
    try:
        from yt_dlp import YoutubeDL
        from yt_dlp.postprocessor.sponsorblock import SponsorBlockPP

        options = {"quiet": True, "no_warnings": True, "socket_timeout": 8, "extractor_retries": 1,
                   "proxy": route_http.active_proxy() or ""}
        with YoutubeDL(options) as client:
            _, found = SponsorBlockPP(client, CATEGORIES).run(dict(info))
    except Exception as exc:
        _warn(f"[SPONSOR_LOOKUP_FAILED] Keeping the whole video: {exc}", video=info.get("id"))
        return []
    merged: list[list[float]] = []
    segments = [c for c in found.get("sponsorblock_chapters") or [] if c.get("type") == "skip"]
    for start, end in sorted((float(c["start_time"]), float(c["end_time"])) for c in segments):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        elif end > start:
            merged.append([start, end])
    if merged and merged[0][0] <= 0 and merged[0][1] >= float(info["duration"]):
        return []  # the whole video is marked; cutting would leave nothing
    return merged


def cut_ranges(path: Path, ranges: list[list[float]], duration: float, ffmpeg_path: str) -> bool:
    """Remove ``ranges`` from a finished file without re-encoding. The file is untouched if that fails."""
    keep: list[tuple[float, float | None]] = []
    position = 0.0
    for start, end in ranges:
        if start - position > 0.1:
            keep.append((position, start))
        position = end
    if duration - position > 0.1:
        keep.append((position, None))
    if not keep or not ranges:
        return False
    quoted = str(path.resolve()).replace("\\", "/").replace("'", "'\\''")
    lines = ["ffconcat version 1.0"]
    for start, end in keep:
        lines += [f"file 'file:{quoted}'", f"inpoint {start:.6f}"] + ([f"outpoint {end:.6f}"] if end is not None else [])
    script = path.with_name(f".{path.stem}.cuts.ffconcat")
    output = path.with_name(f".{path.stem}.cutting{path.suffix}")
    command = [ffmpeg_path, "-nostdin", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0",
               "-i", str(script), "-map", "0", "-dn", "-ignore_unknown", "-c", "copy"]
    if path.suffix.lower() in {".mp4", ".m4a"}:
        command += ["-movflags", "+faststart"]
    try:
        script.write_text("\n".join(lines) + "\n", encoding="utf-8")
        run_subprocess([*command, str(output)], host_env=True, check=True, capture_output=True, text=True)
        if output.stat().st_size == 0:
            raise RuntimeError("FFmpeg wrote an empty file")
        os.replace(output, path)
        return True
    except Exception as exc:
        detail = str(getattr(exc, "stderr", "") or exc).strip()[:400]
        _warn(f"[SPONSOR_CUT_FAILED] Keeping the whole video: {detail}", file=path.name)
        return False
    finally:
        script.unlink(missing_ok=True)
        output.unlink(missing_ok=True)

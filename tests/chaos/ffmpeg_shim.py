"""Deterministic cross-platform FFmpeg shim for Layer 2 Chaos tests."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

_SHIM_BODY = '''"""Deterministic mock FFmpeg for Chaos mux cancellation tests."""
import os
import sys
import time
from pathlib import Path

def main() -> int:
    args = sys.argv[1:]
    if "-version" in args:
        sys.stdout.write("ffmpeg version 6.0-chaos Copyright (c) 2000-2024 the FFmpeg developers\\n")
        return 0
    out_path = Path(args[-1]) if args else None
    if out_path is not None and not str(out_path).startswith("-"):
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(b"CHAOS_MUX_IN_PROGRESS")
    stop_env = os.environ.get("CHAOS_FFMPEG_STOP_FILE", "")
    stop_path = Path(stop_env) if stop_env else None
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if stop_path is not None and stop_path.exists():
            return 1
        if os.environ.get("CHAOS_FFMPEG_FINISH") == "1":
            return 0
        time.sleep(0.03)
    return 1

if __name__ == "__main__":
    raise SystemExit(main())
'''


def create_ffmpeg_shim(shim_dir: Path, stop_file: Path | None = None) -> Path:
    """Create an executable mock ffmpeg binary and return its exact file path."""
    shim_dir = Path(shim_dir)
    shim_dir.mkdir(parents=True, exist_ok=True)
    py_script = shim_dir / "_ffmpeg_shim_impl.py"
    py_script.write_text(_SHIM_BODY, encoding="utf-8")

    if os.name == "nt":
        cmd_path = shim_dir / "ffmpeg.cmd"
        stop_line = f'set "CHAOS_FFMPEG_STOP_FILE={stop_file}"\r\n' if stop_file else ""
        cmd_path.write_text(
            f'@echo off\r\n{stop_line}"{sys.executable}" "{py_script}" %*\r\n',
            encoding="utf-8",
        )
        return cmd_path.resolve()

    exe_path = shim_dir / "ffmpeg"
    stop_line = f'export CHAOS_FFMPEG_STOP_FILE="{stop_file}"\n' if stop_file else ""
    exe_path.write_text(
        f'#!/usr/bin/env sh\n{stop_line}exec "{sys.executable}" "{py_script}" "$@"\n',
        encoding="utf-8",
    )
    mode = exe_path.stat().st_mode
    exe_path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return exe_path.resolve()

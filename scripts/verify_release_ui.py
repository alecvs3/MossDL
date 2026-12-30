#!/usr/bin/env python3
"""Run the real GPUI D3D11 draw benchmark + release smoke test against a compiled mossdl-ui.exe.

Usage:
    python scripts/verify_release_ui.py [path/to/mossdl-ui.exe] [--max-render-p95 6.0]
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

DEFAULT_EXE = Path(__file__).resolve().parent.parent / "rust_migration" / "mossdl-ui" / "target" / "release" / "mossdl-ui.exe"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("exe", nargs="?", default=str(DEFAULT_EXE))
    ap.add_argument("--rows", type=int, default=250)
    ap.add_argument("--max-render-p95", type=float, default=6.0)
    ap.add_argument("--timeout", type=int, default=60)
    args = ap.parse_args()

    exe = Path(args.exe)
    if not exe.is_file():
        print(f"Release binary not found: {exe}", file=sys.stderr)
        return 1

    size_mb = exe.stat().st_size / 1048576
    proc = subprocess.run(
        [str(exe), "--bench-draw", str(args.rows)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=args.timeout,
    )
    if proc.returncode != 0:
        print(f"FAIL: {exe.name} exited with {proc.returncode}", file=sys.stderr)
        print(proc.stderr[-2000:], file=sys.stderr)
        return proc.returncode

    # Parse the JSON report printed to stdout
    text = proc.stdout.strip()
    start = text.rfind("{")
    if start < 0:
        print(f"FAIL: no JSON report in stdout:\n{text}", file=sys.stderr)
        return 1
    report = json.loads(text[start:])

    print(
        f"=== {exe.name} ({size_mb:.2f} MB) ===\n"
        f"  smoke_ok={report['smoke_ok']} pages={report['pages_rendered']} "
        f"langs={report['languages_checked']} icons_ok={report['icons_ok']}\n"
        f"  GPUI render (ms): p50={report['render_p50_ms']:.3f}  p95={report['render_p95_ms']:.3f}  max={report['render_max_ms']:.3f}\n"
        f"  D3D11 frame (ms): p50={report['frame_p50_ms']:.3f}  p95={report['frame_p95_ms']:.3f}  max={report['frame_max_ms']:.3f}\n"
        f"  Live D3D11 RSS:   ws={report['rss_ws_mb']:.2f} MB  priv={report['rss_priv_mb']:.2f} MB"
    )

    failed = []
    if not report.get("smoke_ok"):
        failed.append("smoke_ok is False")
    if not report.get("icons_ok"):
        failed.append("icons_ok is False")
    if report.get("pages_rendered", 0) < 6:
        failed.append(f"pages_rendered={report.get('pages_rendered')}")
    if report.get("render_p95_ms", 999) > args.max_render_p95:
        failed.append(f"render_p95_ms={report['render_p95_ms']} > {args.max_render_p95}")

    if failed:
        print("FAIL: " + "; ".join(failed), file=sys.stderr)
        return 1
    print("PASS: release draw benchmark and smoke test succeeded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

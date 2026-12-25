#!/usr/bin/env python3
"""MossDL LiveWire real-time co-pilot watcher, tracer, and leaderboard CLI.

Streams sub-5ms SSE events from the Rust LiveWire hub, surfaces anomalies and
Ctrl+Shift+M Flight Recorder bundles immediately, and renders causal waterfalls.
Zero external dependencies (Python stdlib only).
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

# Reuse single-source log discovery & formatting from scripts/dev_logs.py
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import dev_logs  # noqa: E402
from livewire.classifier import (  # noqa: E402
    build_leaderboard,
    format_leaderboard,
    render_waterfall,
)


def load_livewire_meta(logs_dir: Path) -> dict[str, Any] | None:
    meta_path = logs_dir / "livewire.json"
    if not meta_path.is_file():
        return None
    try:
        return json.loads(meta_path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        return None


def is_alert_event(ev: dict[str, Any], slow_ms: float) -> bool:
    lvl = str(ev.get("level") or "INFO").upper()
    if dev_logs.LEVEL_WEIGHTS.get(lvl, 2) >= 3:
        return True
    sub = str(ev.get("subsystem") or "")
    if sub in ("livewire:bundle", "ui:ipc_redundant", "cp:escalate", "ui:jank"):
        return True
    dur = ev.get("duration_ms")
    if isinstance(dur, (int, float)) and float(dur) >= slow_ms:
        return True
    ctx = ev.get("context")
    if isinstance(ctx, dict) and ctx.get("python_woke") is True:
        return True
    return False


def _tail_engine_jsonl(
    engine_path: Path,
    stop_event: threading.Event,
    *,
    alerts_only: bool,
    slow_ms: float,
    print_lock: threading.Lock,
) -> None:
    """Tail Python's engine.jsonl alongside Rust's SSE stream so WARN/ERROR/stalls surface live."""
    pos = engine_path.stat().st_size if engine_path.is_file() else 0
    while not stop_event.is_set():
        if not engine_path.is_file():
            time.sleep(0.25)
            continue
        try:
            size = engine_path.stat().st_size
            if size < pos:
                pos = 0  # file rotated
            if size > pos:
                with engine_path.open("rb") as fh:
                    fh.seek(pos)
                    chunk = fh.read()
                    pos = fh.tell()
                for raw in chunk.splitlines():
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(ev, dict):
                        continue
                    if alerts_only and not is_alert_event(ev, slow_ms):
                        continue
                    with print_lock:
                        print(dev_logs.format_event_line(ev), flush=True)
        except OSError:
            pass
        time.sleep(0.15)


def stream_live(
    logs_dir: Path,
    *,
    alerts_only: bool = False,
    slow_ms: float = 50.0,
    replay: int = 25,
    exit_on_bundle: bool = False,
    wait_seconds: float = 15.0,
) -> int:
    deadline = time.time() + wait_seconds
    meta = load_livewire_meta(logs_dir)
    while not meta and time.time() < deadline:
        time.sleep(0.3)
        meta = load_livewire_meta(logs_dir)
    if not meta:
        print(f"[LiveWire] No livewire.json found in {logs_dir}. Start the MossDL dev app first.", file=sys.stderr)
        return 1

    port = meta["port"]
    token = meta["token"]
    url = f"http://127.0.0.1:{port}/stream?replay={replay}"
    print(f"[LiveWire] Connected to 127.0.0.1:{port} (session={meta.get('session_id')}, pid={meta.get('pid')})", flush=True)

    stop_event = threading.Event()
    print_lock = threading.Lock()
    seen_keys: set[tuple[str, Any, Any]] = set()
    tail_thread = threading.Thread(
        target=_tail_engine_jsonl,
        args=(logs_dir / "engine.jsonl", stop_event),
        kwargs={"alerts_only": alerts_only, "slow_ms": slow_ms, "print_lock": print_lock},
        name="livewire-engine-tail",
        daemon=True,
    )
    tail_thread.start()

    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=None) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or line.startswith(":"):
                    continue
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                try:
                    ev = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                dedupe_key = (str(ev.get("tier") or ""), ev.get("id"), ev.get("epoch_ms"))
                if dedupe_key in seen_keys:
                    continue
                seen_keys.add(dedupe_key)
                if len(seen_keys) > 4000:
                    seen_keys.clear()
                if alerts_only and not is_alert_event(ev, slow_ms):
                    continue
                with print_lock:
                    print(dev_logs.format_event_line(ev), flush=True)
                if exit_on_bundle and ev.get("subsystem") == "livewire:bundle":
                    ctx = ev.get("context") if isinstance(ev.get("context"), dict) else {}
                    with print_lock:
                        print(f"[LiveWire] Bundle ready: {ctx.get('bundle_path')}", flush=True)
                    return 0
    except KeyboardInterrupt:
        return 0
    except (urllib.error.URLError, ConnectionError, OSError) as exc:
        print(f"[LiveWire] Stream disconnected: {exc}", file=sys.stderr)
        return 1
    finally:
        stop_event.set()
    return 0


def cmd_bundles(logs_dir: Path, show_latest: bool) -> int:
    bundles_dir = logs_dir / "bundles"
    if not bundles_dir.is_dir():
        print("No Flight Recorder bundles captured yet. Press Ctrl+Shift+M in the dev app!")
        return 0
    files = sorted(bundles_dir.glob("bundle-*.json"), reverse=True)
    if not files:
        print("No Flight Recorder bundles captured yet.")
        return 0
    if show_latest:
        data = json.loads(files[0].read_text(encoding="utf-8", errors="replace"))
        print(f"Bundle:  {files[0]}")
        print(f"Trigger: {data.get('trigger')}  Note: {data.get('note')}")
        print(f"Events:  {data.get('event_count')}  UI State: {json.dumps(data.get('ui_state'))}")
        ix = data.get("interaction_id")
        if ix:
            print("\n" + render_waterfall(ix, data.get("events") or []))
        else:
            for ev in (data.get("events") or [])[-15:]:
                print("  " + dev_logs.format_event_line(ev))
        return 0

    for f in files[:20]:
        print(f"{f.name}  ({f.stat().st_size} bytes)  {f}")
    return 0


def main(argv: list[str] | None = None) -> int:
    dev_logs.configure_utf8_stdio()
    parser = argparse.ArgumentParser(description="MossDL LiveWire live co-pilot watcher & performance analyzer.")
    parser.add_argument("--dir", help="Override data_dir or logs directory.")
    parser.add_argument("--alerts-only", action="store_true", help="Only print WARN/ERROR, bundles, Python wakes, and slow clicks.")
    parser.add_argument("--slow-ms", type=float, default=50.0, help="Slow-click threshold in ms (default: 50).")
    parser.add_argument("--replay", type=int, default=25, help="Replay last N events on connect (default: 25).")
    parser.add_argument("--exit-on-bundle", action="store_true", help="Exit cleanly as soon as a Flight Recorder bundle arrives.")
    parser.add_argument("--follow", action="store_true", help="Keep watching across app restarts; print only bundles, errors and connection changes.")
    parser.add_argument("--warnings", action="store_true", help="With --follow, also print WARN events.")
    parser.add_argument("--since", default="0s", metavar="DURATION", help="With --follow, also report errors from the last DURATION of this app session (e.g. 5m).")
    parser.add_argument("--trace", metavar="IX_ID", help="Render end-to-end causal waterfall for interaction ID (e.g. ix-12).")
    parser.add_argument("--leaderboard", action="store_true", help="Show Top-15 latency leaderboard ranked by wasted user time.")
    parser.add_argument("--bundles", action="store_true", help="List captured Flight Recorder bundles.")
    parser.add_argument("--latest-bundle", action="store_true", help="Inspect the most recent Flight Recorder bundle.")
    args = parser.parse_args(argv)

    logs_dir = dev_logs.resolve_logs_dir(args.dir)
    if args.bundles or args.latest_bundle:
        return cmd_bundles(logs_dir, show_latest=args.latest_bundle)

    if args.trace or args.leaderboard:
        session_meta = dev_logs.load_session_meta(logs_dir)
        events = dev_logs.load_merged_events(logs_dir)
        if session_meta and session_meta.get("session_id"):
            events = dev_logs.filter_events(events, session_id=session_meta["session_id"])
        if args.trace:
            print(render_waterfall(args.trace, events))
            return 0
        rows = build_leaderboard(events)
        print(format_leaderboard(rows))
        return 0

    if args.follow:
        from livewire.follow import follow

        return follow(
            logs_dir,
            load_livewire_meta,
            include_warnings=args.warnings,
            since_secs=dev_logs.parse_duration_seconds(args.since),
        )

    return stream_live(
        logs_dir,
        alerts_only=args.alerts_only,
        slow_ms=args.slow_ms,
        replay=args.replay,
        exit_on_bundle=args.exit_on_bundle,
    )


if __name__ == "__main__":
    raise SystemExit(main())

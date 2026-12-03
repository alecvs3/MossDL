"""Summarise where the Python and Rust host-control engines disagreed in real use.

Reads an engine log (``logs/engine.jsonl``) written by a build that has
``engine/host_control.py`` running in ``shadow`` (compare) mode and groups the
``[HOST_CONTROL_DIVERGENCE]`` lines by decision and host, plus any fallbacks
(``[HOST_CONTROL_RUST_UNAVAILABLE]``) and core restarts. Read-only.

    python scripts/host_control_report.py [--log PATH] [--since 2026-12-02]
"""
from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

TAGS = ("HOST_CONTROL_DIVERGENCE", "HOST_CONTROL_RUST_UNAVAILABLE", "HOST_CONTROL_RUST_RESTARTED",
        "RESOLVE_PACE_ROUNDS_EXHAUSTED", "HOST_CONTROL_MODE_UNREADABLE")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--log", type=Path,
                        default=Path(os.path.expandvars(r"%APPDATA%\ai.transfer.manager\logs\engine.jsonl")))
    parser.add_argument("--since", help="ISO date/time; ignore earlier lines")
    args = parser.parse_args()
    since = datetime.fromisoformat(args.since).replace(tzinfo=timezone.utc).timestamp() if args.since else 0.0

    groups: dict[tuple[str, str, str], list[dict]] = defaultdict(list)
    with open(args.log, encoding="utf-8", errors="replace") as log:
        for line in log:
            if "HOST_CONTROL" not in line and "RESOLVE_PACE" not in line:
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            at = event.get("epoch_ms", 0) / 1000
            if not at and event.get("timestamp"):
                at = datetime.fromisoformat(str(event["timestamp"]).replace("Z", "+00:00")).timestamp()
            message = str(event.get("message", ""))
            tag = next((t for t in TAGS if f"[{t}]" in message), None)
            if tag is None or at < since:
                continue
            ctx = event.get("context") or {}
            key = (tag, str(ctx.get("kind", "")), str(ctx.get("host", ctx.get("method", ""))))
            groups[key].append({"at": at, "message": message, "context": ctx})

    if not groups:
        print("No host-control events found. Is this log from a build with engine/host_control.py, "
              "running in compare (shadow) or Rust mode?")
        return 0
    print(f"{'event':<32} {'decision':<9} {'host':<34} {'count':>5}  first .. last (UTC)")
    for (tag, kind, host), rows in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        first, last = (datetime.fromtimestamp(rows[i]["at"], timezone.utc).strftime("%m-%d %H:%M") for i in (0, -1))
        print(f"{tag:<32} {kind:<9} {host[:34]:<34} {len(rows):>5}  {first} .. {last}")
        for row in rows[-2:]:
            print(f"    {row['message'][:150]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

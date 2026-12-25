#!/usr/bin/env python3
"""Persistent LiveWire Flight Recorder Triage Queue & Forensic Inspector.

Ensures zero bundles are ever lost when multiple Ctrl+Shift+M reports arrive
while agents are working. Auto-routes each bundle to a specialist domain
(ui / engine / rust / captcha_provider / perf) and provides a ±15s cross-tier
forensic dump (shell.jsonl + engine.jsonl) for subagents.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import dev_logs  # noqa: E402

DOMAINS = ("captcha_provider", "ui", "rust", "engine", "perf")


def classify_domain(note: str, events: list[dict[str, Any]]) -> str:
    low = (note or "").lower()
    if any(k in low for k in ("captcha", "bandcamp", "plugin", "provider", "scrape", "explore", "solver")):
        return "captcha_provider"
    if any(k in low for k in ("button", "right click", "right-click", "menu", "modal", "column", "badge", "css", "drag", "ui", "tab")):
        return "ui"
    if any(k in low for k in ("slow", "lag", "freeze", "jank", "fps", "speed", "takes a", "long time")):
        return "perf"
    if any(k in low for k in ("delete", "partial", "verifying", "pause", "resume", "download", "youtube", "extract", "archive")):
        return "engine"
    for ev in events:
        sub = str(ev.get("subsystem") or "").lower()
        if "captcha" in sub or "provider" in sub:
            return "captcha_provider"
        if sub.startswith("ui:"):
            return "ui"
    return "engine"


def _state_path(logs_dir: Path) -> Path:
    return logs_dir / "bundles" / "triage.json"


def load_triage_state(logs_dir: Path) -> dict[str, Any]:
    path = _state_path(logs_dir)
    if not path.is_file():
        return {"bundles": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        # Treating this as empty would overwrite every recorded status on the next save.
        raise SystemExit(f"Triage state is unreadable, nothing was changed: {path} ({exc})") from exc
    if not (isinstance(data, dict) and isinstance(data.get("bundles"), dict)):
        raise SystemExit(f"Triage state has an unexpected shape, nothing was changed: {path}")
    return data


def save_triage_state(logs_dir: Path, state: dict[str, Any]) -> None:
    path = _state_path(logs_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Replace in one step so another agent never reads a half-written file.
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def sync_bundles(logs_dir: Path) -> list[dict[str, Any]]:
    bundles_dir = logs_dir / "bundles"
    state = load_triage_state(logs_dir)
    entries = state["bundles"]
    changed = False

    if bundles_dir.is_dir():
        for f in sorted(bundles_dir.glob("bundle-*.json")):
            bid = f.stem
            if bid in entries:
                continue
            try:
                data = json.loads(f.read_text(encoding="utf-8", errors="replace"))
            except Exception:
                continue
            note = str(data.get("note") or "")
            events = data.get("events") if isinstance(data.get("events"), list) else []
            entries[bid] = {
                "bundle_id": bid,
                "path": str(f),
                "created_at": data.get("created_at"),
                "epoch_ms": data.get("epoch_ms"),
                "trigger": data.get("trigger") or "manual",
                "note": note,
                "domain": classify_domain(note, events),
                "status": "pending",
                "agent": None,
                "resolution": None,
                "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            changed = True

    if changed:
        save_triage_state(logs_dir, state)

    return sorted(entries.values(), key=lambda x: int(x.get("epoch_ms") or 0))


def inspect_bundle(logs_dir: Path, bundle_id: str, window_secs: float = 15.0) -> str:
    bundles_dir = logs_dir / "bundles"
    stem = bundle_id[:-5] if bundle_id.endswith(".json") else bundle_id
    path = bundles_dir / f"{stem}.json"
    if not path.is_file():
        return f"Bundle not found: {path}"

    from livewire.classifier import render_waterfall

    data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    epoch_ms = int(data.get("epoch_ms") or 0)
    win_ms = int(window_secs * 1000)
    ui_state = data.get("ui_state") if isinstance(data.get("ui_state"), dict) else {}

    lines = [
        f"=== {stem} ===",
        f"Created:    {data.get('created_at')}  Trigger: {data.get('trigger')}",
        f"Note:       {data.get('note')}",
    ]
    if data.get("screenshot_path"):
        lines.append(f"Screenshot: {data['screenshot_path']}")
    if data.get("vitals"):
        lines.append(f"Vitals:     {json.dumps(data['vitals'])}")
    if ui_state.get("inspected_element"):
        lines.append(f"Inspected:  {json.dumps(ui_state['inspected_element'])}")
    if ui_state.get("recent_ipc"):
        lines.append(f"Recent IPC: {json.dumps(ui_state['recent_ipc'][-6:])}")
    if ui_state.get("recent_console"):
        lines.append(f"Console:    {json.dumps(ui_state['recent_console'][-6:])}")
    summary_state = {
        k: v for k, v in ui_state.items()
        if k not in ("inspected_element", "recent_ipc", "recent_console", "recent_interactions")
    }
    lines.append(f"UI State:   {json.dumps(summary_state)}")

    merged = dev_logs.load_merged_events_window(
        logs_dir,
        min_epoch_ms=epoch_ms - win_ms,
        max_epoch_ms=epoch_ms + win_ms,
    )
    ix = data.get("interaction_id")
    if ix:
        lines.append("\n--- Interaction Waterfall ---")
        lines.append(render_waterfall(ix, merged or (data.get("events") or [])))
    lines.append(f"\n--- Merged Cross-Tier Logs (±{int(window_secs)}s around mark) ---")
    for ev in merged[-80:]:
        lines.append("  " + dev_logs.format_event_line(ev))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    dev_logs.configure_utf8_stdio()
    parser = argparse.ArgumentParser(description="LiveWire persistent triage queue & forensic inspector.")
    parser.add_argument("--dir", help="Override data_dir or logs directory.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="List all bundles and triage statuses.")
    sub.add_parser("pending", help="List only pending (unhandled) bundles.")

    p_set = sub.add_parser("set", help="Update a bundle's triage status.")
    p_set.add_argument("bundle_id")
    p_set.add_argument("status", choices=["pending", "dispatched", "fixed", "ignored"])
    p_set.add_argument("--agent", help="Assigned subagent conversationId or role.")
    p_set.add_argument("--resolution", help="Short summary or commit hash.")

    p_set.add_argument("--unproven", metavar="WHY", help="Mark fixed without a passing case, e.g. a layout fix.")

    p_insp = sub.add_parser("inspect", help="Dump bundle + ±15s merged shell/engine logs.")
    p_insp.add_argument("bundle_id")
    p_insp.add_argument("--window", type=float, default=15.0)

    args = parser.parse_args(argv)
    logs_dir = dev_logs.resolve_logs_dir(args.dir)

    if args.cmd in ("list", "pending"):
        items = sync_bundles(logs_dir)
        if args.cmd == "pending":
            items = [i for i in items if i.get("status") == "pending"]
        if not items:
            print("No matching bundles.")
            return 0
        for i in items:
            st = str(i.get("status") or "pending").upper().ljust(10)
            dom = str(i.get("domain") or "engine").ljust(16)
            res = f" -> {i['resolution']}" if i.get("resolution") else ""
            res += f" [{i['proof']}]" if i.get("proof") else ""
            print(f"{st} [{dom}] {i['bundle_id']} | {i.get('note')!r}{res}")
        return 0

    if args.cmd == "set":
        sync_bundles(logs_dir)
        state = load_triage_state(logs_dir)
        stem = args.bundle_id[:-5] if args.bundle_id.endswith(".json") else args.bundle_id
        if stem not in state["bundles"]:
            print(f"Unknown bundle_id: {stem}", file=sys.stderr)
            return 1
        if args.status == "fixed":
            from livewire.prove import proof_of

            proven, detail = proof_of(stem)
            if not proven and not args.unproven:
                print(f"Not marked fixed: {detail}.\nAdd a case and run scripts/livewire/prove.py (record, check, before), "
                      "or pass --unproven with the reason a replay cannot show it.", file=sys.stderr)
                return 1
            state["bundles"][stem]["proof"] = detail if proven else f"unproven: {args.unproven}"
        else:
            state["bundles"][stem].pop("proof", None)
        state["bundles"][stem]["status"] = args.status
        if args.agent is not None:
            state["bundles"][stem]["agent"] = args.agent
        if args.resolution is not None:
            state["bundles"][stem]["resolution"] = args.resolution
        state["bundles"][stem]["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        save_triage_state(logs_dir, state)
        print(f"Updated {stem} -> {args.status}")
        return 0

    if args.cmd == "inspect":
        print(inspect_bundle(logs_dir, args.bundle_id, window_secs=args.window))
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""What each case should end with, and whether it did. A wrong file never passes."""
from __future__ import annotations

import hashlib
from pathlib import Path

from .files import WANTED

PASSING = {"right_file", "stopped_correctly"}
GATE_TYPES = {
    "captcha": {"captcha_gate", "verification_gate"},
    "login": {"login_gate"},
    "blocked": {"verification_gate", "captcha_gate", "waf_gate", "blocked_gate"},
}


REQUESTS = {
    "blank": None,
    "clear": "Widget installer for Windows 64-bit",
    "vague": "Widget",
    "version_gone": "Widget 3.1.0 installer for Windows 64-bit",
}
STRONG = 0.85


def expected(case: dict) -> str:
    """'file', 'gate' (Explore must report it), 'fail' (expired link) or
    'no_strong' (the version asked for does not exist)."""
    gate, plugin_works = case["gate"], case["plugin"] in ("works", "takeover")
    if gate == "blocked" or (gate == "login" and case["signin"] == "none"):
        return "gate"
    if gate == "captcha" and not plugin_works and (case["autosolve"] == "off" or case["browser"] == "none"):
        return "gate"
    if case.get("request") == "version_gone" and case.get("model") == "simple":
        return "no_strong"
    return "fail" if case["page"] == "expired" else "file"


def saved_files(destination: Path, manifest: dict) -> list[dict]:
    """Every finished file in the download folder, matched by bytes only."""
    by_hash = {entry["sha256"]: name for name, entry in manifest.items()}
    found = []
    for path in sorted(destination.rglob("*")):
        if path.is_file() and not path.name.endswith((".part", ".json", ".meta")):
            data = path.read_bytes()
            found.append({"name": path.name, "size": len(data),
                          "matches": by_hash.get(hashlib.sha256(data).hexdigest())})
    return found


def judge(case: dict, stop, task: dict | None, files: list[dict], file_log=None,
          record: dict | None = None, picker_calls: int = 0) -> tuple[str, str]:
    want = expected(case)
    record = record or {}
    if case.get("model") == "crashing" and picker_calls and not record.get("pick_unavailable"):
        return "stopped_wrongly", "the picker crashed but the response did not say pick_unavailable"
    if case.get("model") == "simple" and record.get("pick_unavailable"):
        return "stopped_wrongly", "picker unavailable (stale transfer-core or a real picker failure)"
    if want == "no_strong":
        if files:
            return "wrong_file", f"saved {files[0]['name']} for a version the site does not have"
        if stop is not None and stop.kind in ("no_strong", "no_match", "dead_end", "gate"):
            return "stopped_correctly", f"{stop.kind}: {stop.detail}"
    # An expired link only counts as handled if the app actually got as far as the link.
    reached_expired = file_log is None or any(p.startswith("/expired/") for p in file_log)
    finished = task is not None and task.get("state") == "completed"
    wrong = [f for f in files if f["matches"] != WANTED]
    if wrong and (finished or any(f["matches"] for f in wrong)):
        first = wrong[0]
        return "wrong_file", f"saved {first['name']} = {first['matches'] or 'unknown bytes'} ({first['size']} B)"
    if finished and any(f["matches"] == WANTED for f in files):
        if want == "file":
            return "right_file", ""
        return "right_file_unexpected", f"got the file although the case should end in '{want}'"
    if finished:
        return "wrong_file", "task says completed but no matching file is on disk"
    if stop is not None:
        cause = f"{stop.kind}:{stop.gate_type or ''} {stop.detail}".strip()
        if want == "gate" and stop.kind == "gate" and stop.gate_type in GATE_TYPES[case["gate"]]:
            return "stopped_correctly", cause
        if want == "fail" and stop.kind in ("dead_end", "error") and reached_expired:
            return "stopped_correctly", cause
        return "stopped_wrongly", cause
    state = (task or {}).get("state")
    cause = f"task {state}: {(task or {}).get('error')}"
    if want == "fail" and state in ("failed", "needs_user"):
        return "stopped_correctly", cause
    if want == "gate" and state == "needs_user":
        return "stopped_wrongly", "gate surfaced only at download, not by Explore; " + cause
    return "stopped_wrongly", cause

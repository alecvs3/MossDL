"""Result-file locations and the run-id rule every request goes through."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

from ..runner import RESULTS

log = logging.getLogger("dashboard.paths")
BENCHMARK = Path(__file__).resolve().parents[2]
STATIC = Path(__file__).resolve().parent / "static"
RUN_ID = re.compile(r"[A-Za-z0-9._-]{1,80}")
_RESERVED = re.compile(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?")


class BadRequest(ValueError):
    """A request the dashboard refuses; the message is shown to the operator."""


def run_id(value: object) -> str:
    text = value if isinstance(value, str) else ""
    if not RUN_ID.fullmatch(text) or text.startswith(("-", ".")) or text.endswith(".") or _RESERVED.fullmatch(text):
        raise BadRequest("run-id must use only letters, digits, '.', '_' and '-', start with a letter or digit, "
                         "and not be a reserved name")
    if text.lower().endswith((".events", ".env", ".dashboard")):
        raise BadRequest("run-id must not end in .events, .env or .dashboard (those are companion files)")
    return text


def file(rid: str, kind: str) -> Path:
    """kind: jsonl | events.jsonl | env.json | log | dashboard.json"""
    return RESULTS / f"{run_id(rid)}.{kind}"


def read_json(path: Path) -> dict:
    """A JSON object from disk, or {} when the file does not exist. Corrupt files raise BadRequest."""
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise BadRequest(f"{path.name} is not valid JSON: {exc}") from exc
    return data if isinstance(data, dict) else {}


def run_ids() -> list[str]:
    """Every run with a result or events file, newest activity first."""
    newest: dict[str, float] = {}
    for path in RESULTS.glob("*.jsonl"):
        rid = path.name.removesuffix(".jsonl").removesuffix(".events")
        try:
            newest[run_id(rid)] = max(newest.get(rid, 0.0), path.stat().st_mtime)
        except BadRequest as exc:
            log.warning("not listing results/%s: %s", path.name, exc)
    return sorted(newest, key=newest.__getitem__, reverse=True)

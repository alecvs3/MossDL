"""API routes. Every function returns plain data; server.py does the HTTP."""

from __future__ import annotations

import subprocess

from . import config, isolation_view, paths, procs, progress, runs
from .paths import BadRequest

DOWNLOADS = {"jsonl": ("jsonl", "application/x-ndjson"), "events": ("events.jsonl", "application/x-ndjson"),
             "log": ("log", "text/plain; charset=utf-8"), "env": ("env.json", "application/json")}


def status() -> dict:
    return {"active": [{"run_id": r["run_id"], "pid": r["pid"], "started": r["started"],
                        "stopping": procs.stopping(r["run_id"] or "")} for r in procs.runners()]}


def live(rid: str | None) -> dict:
    """Snapshot of the asked-for run; without one, the active run (the longest-running one), else the newest."""
    active = status()["active"]
    if rid is None:
        newest = [r["run_id"] for r in active if r["run_id"]][:1] or paths.run_ids()[:1]
        rid = newest[0] if newest else None
    return {"active": active, "run": progress.tracker(rid).snapshot() if rid else None}


def change_mark(data: dict) -> tuple:
    run = data["run"] or {}
    return (run.get("run_id"), run.get("version"), run.get("state"), run.get("stopping"), repr(data["active"]))


def get(path: str, allow_concurrent: bool) -> tuple[str, object, str | None]:
    """(content kind, payload, download name); kind 'json' means the payload is plain data."""
    parts = path.strip("/").split("/")[1:]
    if parts == ["meta"]:
        return "json", {**config.meta(), "allow_concurrent": allow_concurrent}, None
    if parts == ["status"]:
        return "json", status(), None
    if parts == ["isolation"]:
        return "json", isolation_view.panel(), None
    if parts == ["runs"]:
        return "json", runs.listing(), None
    if len(parts) == 3 and parts[0] == "runs":
        rid = paths.run_id(parts[1])
        if parts[2] == "summary":
            return "json", runs.summary(rid), None
        if parts[2] == "resume":
            run_config, missing = runs.resume_plan(rid)
            return "json", {"missing": missing, "command": command(run_config, resume=True)}, None
        if parts[2] == "csv":
            return "text/csv; charset=utf-8", runs.summary_csv(rid), f"{rid}.summary.csv"
        if parts[2] in DOWNLOADS:
            kind, content_type = DOWNLOADS[parts[2]]
            source = paths.file(rid, kind)
            if not source.is_file():
                raise LookupError(f"{source.name} does not exist")
            return content_type, source.read_bytes(), source.name
    raise LookupError(f"no such endpoint: {path}")


def command(run_config: dict, resume: bool = False) -> str:
    return subprocess.list2cmdline(["python", *config.argv(run_config, resume)[1:]])  # shown, never executed


def post(path: str, body: object, allow_concurrent: bool) -> dict:
    if path == "/api/preview":
        return {"command": command(config.validate(body))}
    if path == "/api/start":
        return procs.start(config.validate(body), allow_concurrent=allow_concurrent)
    if path in ("/api/stop", "/api/resume"):
        rid = paths.run_id(body.get("run_id") if isinstance(body, dict) else None)
        return procs.stop(rid) if path == "/api/stop" else runs.resume(rid, allow_concurrent)
    raise LookupError(f"no such endpoint: {path}")


__all__ = ["BadRequest", "change_mark", "get", "live", "post", "status"]

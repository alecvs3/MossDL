"""Rebuild archive volumes that could not be downloaded, when PAR2 files came with the set."""
from __future__ import annotations

import asyncio
import re
from pathlib import Path
from typing import Any

from .archive_joiner import MultiPartDetector
from .file_ownership import path_key
from .models import DownloadTask
from .telemetry import telemetry_bus

_FINISHED = {"completed", "failed", "canceled"}


def par2_base(name: str) -> str:
    """The set a PAR2 file belongs to: "pack" for pack.par2 and pack.vol3+4.par2."""
    return re.sub(r"(\.vol\d+[+-]\d+)?\.par2$", "", name, flags=re.IGNORECASE).casefold()


def _name(task: DownloadTask) -> str:
    return str(task.display_name or "")


def belongs_to_set(task: DownloadTask) -> bool:
    return _name(task).lower().endswith(".par2") or MultiPartDetector.detect(_name(task)) is not None


def incomplete_set(tasks: list[DownloadTask], task: DownloadTask) -> tuple[list[DownloadTask], list[DownloadTask]] | None:
    """The finished and failed volumes of the set `task` belongs to, once PAR2 is the way left to complete it."""
    folder = path_key(task.destination)
    nearby = [t for t in tasks if path_key(t.destination) == folder]
    par2 = [t for t in nearby if _name(t).lower().endswith(".par2")]
    if not any(t.state == "completed" for t in par2):
        return None
    volumes: dict[str, list[DownloadTask]] = {}
    for item in nearby:
        info = MultiPartDetector.detect(_name(item))
        if info:
            volumes.setdefault(info.base_name.casefold(), []).append(item)
    for base, members in volumes.items():
        helpers = [t for t in par2 if base.startswith(par2_base(_name(t)))]
        if task.id not in {t.id for t in members + helpers} or not any(t.state == "completed" for t in helpers):
            continue
        done = [t for t in members if t.state == "completed"]
        failed = [t for t in members if t.state == "failed"]
        if done and failed and all(t.state in _FINISHED for t in members + helpers):
            return done, failed
    return None


async def rebuild(service: Any, task: DownloadTask) -> DownloadTask | None:
    """Create the volumes that failed and finish their downloads. Returns a volume of the completed set."""
    found = incomplete_set(service.store.list(), task) if belongs_to_set(task) else None
    if found is None:
        return None
    done, failed = found
    folder = Path(task.destination)
    helpers = {t.id for t in service.store.list() if t.state == "completed" and _name(t).lower().endswith(".par2")
               and path_key(t.destination) == path_key(folder)}
    attempt = frozenset(helpers | {t.id for t in done + failed})
    if attempt in service._volume_rebuilds:
        return None  # Nothing new arrived since the last try, or it is running.
    service._volume_rebuilds.add(attempt)
    source = folder / _name(done[0])
    try:
        report = await asyncio.to_thread(service.archive_backend.repair, source, None, job_id=f"par2-{done[0].id}")
    except Exception as exc:
        report = {"status": "unusable", "reason": str(exc)[:300]}
    telemetry_bus.record(
        level="INFO" if report.get("status") == "repaired" else "WARN", subsystem="engine:archive",
        message=f"[ARCHIVE_VOLUMES_REBUILD_{str(report.get('status')).upper()}] {report.get('reason') or source.name}",
        context={"failed": [_name(t) for t in failed], **report}, tier="engine")
    if report.get("status") != "repaired":
        return None
    created = {str(name).casefold(): folder / str(name) for name in report.get("created_files") or []}
    for item in failed:
        path = created.get(_name(item).casefold())
        current = service.store.get(item.id)
        if path is None or current is None or current.state != "failed":
            continue
        service._record_task_file(current, path, created=True)
        current.size = current.completed_bytes = path.stat().st_size
        current.integrity_state = "verified"  # PAR2 checks the content of every file it writes.
        service._transition(current, "completed", "TaskCompleted")
    return done[0]

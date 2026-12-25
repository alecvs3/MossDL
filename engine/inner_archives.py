"""Archives found inside an unpacked download: what they hold, and unpacking them when the person asks."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any
from uuid import uuid4

from .archive_joiner import ARCHIVE_COMPLETE_PREFIX, ARCHIVE_STAGING_PREFIX, MultiPartDetector
from .models import ArchiveJob
from .telemetry import telemetry_bus

LAST_ZIP = 999999  # how find_package_siblings numbers the closing .zip of a .z01 set
MAX_ARCHIVES = 20
MAX_LISTED = 200
_MULTIPART = {"part_archive", "numbered_rar", "multipart_zip"}


def _log(reason: str, **context: Any) -> None:
    telemetry_bus.record(level="INFO", subsystem="engine:archive", tier="engine",
                         message=f"[INNER_ARCHIVE] {reason}", context=context)


def _files(root: Path) -> list[Path]:
    """Files in the output and in the folders directly inside it; deeper archives belong to the program itself."""
    if not root.is_dir():
        return []
    folders = [root] + [p for p in root.iterdir() if p.is_dir() and not p.is_symlink() and not p.name.startswith(ARCHIVE_STAGING_PREFIX)]
    return [p for folder in folders for p in folder.iterdir()
            if p.is_file() and not p.is_symlink() and not p.name.startswith((ARCHIVE_STAGING_PREFIX, ARCHIVE_COMPLETE_PREFIX))]


def inside(job: ArchiveJob) -> list[dict[str, Any]]:
    """Archives a finished extraction left. A folder shared with other downloads is not searched: they would be listed too."""
    if job.operation != "extract":
        return []
    if Path(job.output_directory) == Path(job.input_path).parent:
        _log("shared_folder_not_searched", job_id=job.id)
        return []
    try:
        return find_inner_archives(job.output_directory)
    except OSError as exc:
        _log("folder_not_read", job_id=job.id, error=type(exc).__name__)
        return []


def find_inner_archives(output: str | Path) -> list[dict[str, Any]]:
    """One row per archive or split set, named by the file that opens it."""
    root = Path(output)
    sets: set[tuple[str, str, str]] = set()
    found: list[dict[str, Any]] = []
    for path in _files(root):
        info = MultiPartDetector.detect(path)
        if info and (info.format_type in _MULTIPART or MultiPartDetector.is_zero_copy_split_archive(info.base_name)):
            sets.add((str(path.parent), info.base_name, info.format_type))
        elif not info and (single := MultiPartDetector.detect_single_archive(path)):
            found.append({"path": str(path), "name": path.name, "base": single[0], "format": single[1], "parts": 1,
                          "missing": [], "size": path.stat().st_size, "files": [path]})
    for folder, base, kind in sets:
        parts = dict(MultiPartDetector.find_package_siblings(Path(folder), base, kind))
        if not parts:
            _log("set_without_parts", base=base, format=kind)
            continue
        numbers = [n for n in parts if n != LAST_ZIP]
        missing = [n for n in range(1, max(numbers) + 1) if n not in parts] if numbers else []
        if kind == "multipart_zip" and LAST_ZIP not in parts:
            missing.append(max(numbers) + 1)
        opener = parts[min(parts)]
        files = [parts[n] for n in sorted(parts)]
        found = [f for f in found if f["files"][0] not in files]  # name.zip of name.z01 is one set, not two
        found.append({"path": str(opener), "name": opener.name, "base": base, "format": kind, "parts": len(parts),
                      "missing": missing,
                      "size": sum(f.stat().st_size for f in files), "files": files})
    if len(found) > MAX_ARCHIVES:
        _log("too_many", found=len(found), shown=MAX_ARCHIVES)
    return sorted(found, key=lambda f: f["path"])[:MAX_ARCHIVES]


def _finished_job(service: Any, task_id: str) -> ArchiveJob:
    """The download's latest finished extraction: its folder is the only place looked in."""
    jobs = [j for j in service.store.list_archive_jobs(task_id) if j["operation"] == "extract" and j["state"] == "completed"]
    if not jobs:
        raise ValueError("this download has no finished extraction")
    return service.store.get_archive_job(max(jobs, key=lambda j: j.get("updated_at") or 0)["id"])


def preview(service: Any, task_id: str) -> dict[str, Any]:
    """The archives inside a finished extraction and the files each one would unpack."""
    job = _finished_job(service, task_id)
    rows = []
    for found in inside(job):
        row = {k: found[k] for k in ("path", "name", "parts", "missing", "size")}
        try:
            if found["missing"]:
                raise ValueError(f"missing part {found['missing'][0]}")
            listed = service.archive_backend.list(found["path"], job.password_ref)
            files = [e for e in listed["entries"] if not e["directory"]]
            row |= {"entries": [{"path": e["path"], "size": e["size"]} for e in files[:MAX_LISTED]],
                    "files": len(files), "unpacked_size": listed["expanded_bytes"], "encrypted": listed["encrypted"]}
        except Exception as exc:  # one unreadable archive still leaves the others to choose from
            row |= {"entries": [], "files": None, "unpacked_size": None, "error": str(exc)[:200],
                    "encrypted": "password" in str(exc)}
            _log("not_listed", name=found["name"], error=str(exc)[:200])
        rows.append(row)
    task = service.store.get(task_id)
    return {"archives": rows, "deletes_archives": service._delete_archives_after_extract_enabled([task] if task else [])}


def unpack(service: Any, task_id: str, path: str) -> dict[str, Any]:
    """Queue one archive that `preview` shows, into a folder of its own beside it."""
    outer = _finished_job(service, task_id)
    found = next((f for f in inside(outer) if f["path"] == path), None)
    if found is None:
        raise ValueError("this archive is no longer in the extracted folder")
    if found["missing"]:
        raise ValueError(f"missing part {found['missing'][0]}")
    first = Path(found["path"])
    output = first.parent / service._package_folder_name(found["base"])
    manifest = [{"part_number": n, "path": str(p), "size": p.stat().st_size} for n, p in enumerate(found["files"], 1)]
    key = hashlib.sha256(f"inner|{task_id}|{first}|{first.stat().st_mtime_ns}".encode()).hexdigest()

    def job(package_key: str) -> tuple[ArchiveJob, bool]:
        return service.store.insert_or_get_archive_job(ArchiveJob(
            id=str(uuid4()), task_id=task_id, input_path=str(first), output_directory=str(output), format=found["format"],
            password_ref=outer.password_ref, policy=service.resources.policy.to_dict(), state="queued",
            package_key=package_key, operation="extract", part_manifest=manifest, expected_size=found["size"]))

    queued, created = job(key)
    if not created and queued.state in {"completed", "failed", "canceled", "needs_user"}:
        queued, created = job(f"{key}:{uuid4()}")  # asked for again after an earlier try ended
    if created:
        service._archive_event("ArchiveQueued", queued)
    _log("unpack_requested", name=found["name"], parts=found["parts"], new=created, state=queued.state)
    if queued.state == "queued":
        service._schedule_archive_job(queued.id)
    return queued.to_dict()

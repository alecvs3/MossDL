"""Post-download completion and archive orchestration extracted from EngineService."""
from __future__ import annotations

from . import archive_policy
from . import inner_archives
from . import lifecycle
from . import missing_volumes
from .archive_backend import ArchiveBackend
from .archive_backend import ArchiveNoSpace
from .archive_backend import ArchiveStalled
from .archive_backend import completion_sentinel_path
from .archive_joiner import BinaryPartJoiner
from .archive_joiner import MultiPartDetector
from .archive_joiner import produced_file_manifest
from .collection_packages import is_collection_package
from .db import TaskStore
from .errors import DownloadCanceled
from .errors import NeedsUser
from .file_ownership import free_path
from .file_ownership import path_key
from .hashing import file_digest
from .models import ArchiveJob
from .models import DownloadTask
from .paths import validate_directory
from .service_common import _ARCHIVE_OUTCOME_CODES
from .service_common import _ARCHIVE_RETRYABLE_STATES
from .service_common import _ARCHIVE_USER_FAILURE_PREFIXES
from .service_common import _INTEGRITY_PASS_STATES
from .service_common import _TaskControl
from .service_common import _redact_diagnostic
from . import service as _svc
from pathlib import Path
from typing import Any
from uuid import uuid4
import asyncio
import hashlib
import json
import os
import re
import time


def archive_package_key(task: DownloadTask, path: Path, info: Any) -> str:
    identity = f"{task.id}|{path.parent}|{info.base_name.casefold()}|{info.format_type}"
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()

def archive_event(
    self,
    event_type: str,
    job: ArchiveJob,
    *,
    reason: str | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    payload = {
        "job_id": job.id,
        "package_key": job.package_key,
        "operation": job.operation,
        "output_directory": job.output_directory,
        "state": job.state,
        "revision": job.revision,
        "recovery_reason": job.recovery_reason,
        "progress_bytes": job.progress_bytes,
        "expected_size": job.expected_size,
        "observed_size": job.observed_size,
        "observed_digest": job.observed_digest,
        "error": _redact_diagnostic(job.error) if job.error else None,
    }
    if reason:
        payload["reason"] = reason
    if extra:
        for k in ("extracted_bytes", "total_bytes", "extracted_files", "total_files", "speed_bps"):
            if k in extra and extra[k] is not None:
                payload[k] = extra[k]
    dedupe_suffix = f"{job.revision}:{payload.get('extracted_bytes', job.progress_bytes)}" if extra else str(job.revision)
    self.events.emit(event_type, job.task_id or None, payload,
                     f"archive:{job.id}:{event_type}:{dedupe_suffix}")
    if event_type in {"ArchiveFailed", "ArchiveNeedsUser", "ArchiveCanceled"}:
        # The event alone reached only the UI; engine.jsonl said nothing when a
        # 47 GB extraction failed for lack of space, so the log read as a hang.
        _svc.telemetry_bus.record(
            level="INFO" if event_type == "ArchiveCanceled" else "WARN",
            subsystem="engine:archive",
            message=(f"[{_ARCHIVE_OUTCOME_CODES[event_type]}] {job.package_key or job.input_path}: "
                     f"{payload['error'] or reason or job.state}"),
            context={"job_id": job.id, "task_id": job.task_id, "package_key": job.package_key,
                     "operation": job.operation, "output_directory": job.output_directory,
                     "error": payload["error"], "reason": reason},
            tier="engine",
        )
    self._apply_archive_stage(event_type, job, extra=extra)

def archive_stage_target(self, job: ArchiveJob) -> DownloadTask | None:
    if job.task_id:
        target = self.store.get(job.task_id)
        if target:
            return target
    if job.package_key:
        package_tasks = (
            self.store.list_by_package_key(job.package_key)
            if isinstance(self.store, TaskStore)
            else [t for t in self.store.list() if t.package_key == job.package_key]
        )
        leader = next((t for t in package_tasks if t.id == job.package_leader_id), None)
        target = leader or (package_tasks[0] if package_tasks else None)
        if target:
            return target
    _svc.telemetry_bus.record(
        level="DEBUG",
        subsystem="engine:archive",
        message=f"[ARCHIVE_STAGE_ORPHAN] Archive event {job.id} has no live task for lifecycle stage update",
        context={"job_id": job.id, "package_key": job.package_key, "task_id": job.task_id},
    )
    return None

def apply_archive_stage(
    self,
    event_type: str,
    job: ArchiveJob,
    *,
    extra: dict[str, Any] | None = None,
) -> None:
    stage = lifecycle.ARCHIVE_EVENT_STAGE_MAP.get(event_type)
    if event_type not in lifecycle.ARCHIVE_EVENT_STAGE_MAP:
        _svc.telemetry_bus.record(
            level="DEBUG",
            subsystem="engine:archive",
            message=f"[ARCHIVE_EVENT_UNMAPPED] Archive event '{event_type}' has no lifecycle stage mapping",
            context={"job_id": job.id, "event_type": event_type},
        )
        return
    target = self._archive_stage_target(job)
    if target is None:
        return
    detail = lifecycle.archive_event_detail(event_type, job.to_dict())
    if extra:
        for k in ("extracted_bytes", "total_bytes", "extracted_files", "total_files", "speed_bps"):
            if k in extra and extra[k] is not None:
                detail[k] = extra[k]
    if event_type == "ArchiveProgress":
        detail["repairing"] = bool(extra and extra.get("repairing"))
    if event_type == "ArchiveQueued":
        detail["parts"] = len(job.part_manifest or [])
    if stage is None:
        # Detail-only refresh (progress ticks, failures) â€” never a silent bail:
        # the failure/progress detail is recorded on the current stage.
        if target.stage:
            self._transition_stage(target, target.stage, detail, source=f"archive:{event_type}", refresh_only=True)
        else:
            self._log_task(target, "debug", "lifecycle",
                           f"Archive event '{event_type}' arrived before any lifecycle stage existed",
                           {"event_type": event_type, "job_id": job.id})
        return
    self._transition_stage(target, stage, detail, source=f"archive:{event_type}")

def report_incomplete_package(self, task: DownloadTask, candidate: Path, info: Any) -> None:
    """Surface a multipart package whose volume set has a hole.

    `is_package_complete` requires contiguity from part 1. A gap means
    extraction is impossible, so the user has to re-fetch the missing volume;
    staying quiet here is the silent cascade bail AGENTS.md forbids. Sources
    are never deleted on this path -- no archive job is created at all.
    """
    siblings = MultiPartDetector.find_package_siblings(candidate.parent, info.base_name, info.format_type)
    found = sorted({number for number, _path in siblings})
    highest = max(found) if found else 0
    missing = [number for number in range(1, highest + 1) if number not in found]
    detail = {
        "package": info.base_name,
        "format": info.format_type,
        "directory": str(candidate.parent),
        "found_parts": found,
        "missing_parts": missing,
        "highest_part_seen": highest,
    }
    self._log_task(
        task, "warning", "archive",
        f"[ARCHIVE_PACKAGE_INCOMPLETE] Incomplete package '{info.base_name}': "
        f"missing volume(s) {missing or '(trailing volume(s) after ' + str(highest) + ')'}; "
        f"extraction skipped and every downloaded volume kept",
        detail,
    )
    self.events.emit(
        "ArchivePackageIncomplete",
        task.id,
        {"task_id": task.id, **detail},
        dedupe_key=f"archive_incomplete:{info.base_name}:{candidate.parent}",
    )

def package_folder_name(base_name: str) -> str:
    """Sanitize a multipart package base name for use as a subfolder name."""
    if not base_name:
        return "Package"
    # For split archives like `MyGame.7z.001` / `MyGame.tar.gz.001`, `info.base_name`
    # still carries the inner archive suffix (`MyGame.7z`); strip it so the output
    # folder is `MyGame` rather than `MyGame.7z`.
    single = MultiPartDetector.detect_single_archive(base_name)
    if single is not None:
        base_name = single[0]
    sanitized = re.sub(r"[\x00/\\:*?\"<>|]", "_", base_name)
    sanitized = re.sub(r"\.{2,}", ".", sanitized).strip(". ")
    return sanitized or "Package"

def already_in_package_folder(cls, dest: Path, base_name: str) -> bool:
    """True when dest's leaf folder already matches the package base name."""
    leaf = (dest.name or "").strip().lower()
    if not leaf or not base_name:
        return False
    raw = cls._package_folder_name(base_name).lower()
    if leaf == raw:
        return True
    norm_leaf = re.sub(r"[^a-z0-9]+", "", leaf)
    norm_base = re.sub(r"[^a-z0-9]+", "", raw)
    return bool(norm_leaf and norm_base and (norm_leaf == norm_base or norm_base.startswith(norm_leaf)))

def auto_extract_enabled(self, tasks: list[DownloadTask]) -> bool:
    for t in tasks:
        ctx = t.browser_context or {}
        if "auto_extract" in ctx and ctx["auto_extract"] is not None:
            return bool(ctx["auto_extract"])
    return bool(self._ui_settings()["general"].get("autoExtractArchives", True))

def package_subfolder_enabled(self, tasks: list[DownloadTask]) -> bool:
    for t in tasks:
        ctx = t.browser_context or {}
        if "package_subfolder" in ctx and ctx["package_subfolder"] is not None:
            return bool(ctx["package_subfolder"])
    return bool(self._ui_settings()["general"].get("packageSubfolder", True))

def extract_root_path(self, tasks: list[DownloadTask]) -> str:
    for t in tasks:
        ctx = t.browser_context or {}
        if ctx.get("extract_path"):
            return str(ctx["extract_path"])
    return str(self._ui_settings()["general"].get("extractPath", "") or "")

def direct_unpack_mode(self, tasks: list[DownloadTask]) -> str:
    for t in tasks:
        ctx = t.browser_context or {}
        if ctx.get("direct_unpack_mode"):
            return str(ctx["direct_unpack_mode"])
    return str(self._ui_settings()["general"].get("directUnpackMode", "auto") or "auto")

def delete_archives_after_extract_enabled(self, tasks: list[DownloadTask]) -> bool:
    for t in tasks:
        ctx = t.browser_context or {}
        if "delete_archives_after_extract" in ctx and ctx["delete_archives_after_extract"] is not None:
            return bool(ctx["delete_archives_after_extract"])
    return bool(self._ui_settings()["general"].get("deleteArchivesAfterExtract", True))

def apply_archive_cleanup_result(self, job: ArchiveJob, deleted_count: int) -> None:
    target = self._archive_stage_target(job)
    if target is None:
        return
    self._transition_stage(target, "completed", {
        **lifecycle.archive_event_detail("ArchiveCompleted", job.to_dict()),
        "cleanup_deleted_files": deleted_count,
        "inner_archives": len(inner_archives.inside(job)),
    }, source="archive:cleanup_done")

def archive_source_paths(job: ArchiveJob) -> set[str]:
    sources = {str(Path(entry.get("path", "")).resolve()) for entry in (job.part_manifest or []) if entry.get("path")}
    if job.input_path:
        sources.add(str(Path(job.input_path).resolve()))
    return sources

def archive_produced_files(self, output: Path, job: ArchiveJob) -> list[Path]:
    """Files produced by extraction, excluding sources and staging leftovers."""
    entries = produced_file_manifest(output, self._archive_source_paths(job))
    return [Path(entry["path"]) for entry in entries]

async def cleanup_archive_sources(self, job: ArchiveJob) -> int | None:
    """Idempotent, symlink-safe deletion of source volumes after verification.

    Returns the number deleted, or ``None`` when the sources are still locked
    (the job must remain in ``cleanup_pending`` so boot recovery retries).
    """
    candidates: list[Path] = [Path(entry.get("path", "")) for entry in (job.part_manifest or []) if entry.get("path")]
    if job.input_path and Path(job.input_path) not in candidates:  # part 1 is usually in the manifest too
        candidates.append(Path(job.input_path))
    existing = [path for path in candidates if path.is_file() and not path.is_symlink()]
    if existing and not ArchiveBackend.wait_for_path_release(existing, timeout=30.0):
        _svc.telemetry_bus.record(
            level="WARN",
            subsystem="engine:archive",
            message="[ARCHIVE_CLEANUP_BLOCKED] Source volumes are still locked after extraction",
            context={"job_id": job.id, "paths": [str(path) for path in existing][:8]},
        )
        return None
    deleted = 0
    failed: list[str] = []
    for part_path in existing:
        if await self._unlink_with_retry(part_path, attempts=5):
            deleted += 1
        else:
            failed.append(str(part_path))
    if failed:
        # Undeleted sources keep the job in cleanup_pending so boot recovery
        # retries; reporting completion here would leak the source volumes.
        _svc.telemetry_bus.record(
            level="WARN",
            subsystem="engine:archive",
            message="[ARCHIVE_CLEANUP_INCOMPLETE] Source volumes remain after cleanup; will retry on next boot",
            context={"job_id": job.id, "deleted": deleted, "failed_count": len(failed),
                     "failed": failed[:8]},
        )
        return None
    return deleted

async def unlink_with_retry(path: Path, attempts: int = 5) -> bool:
    """Delete a file, retrying transient Windows sharing violations."""
    delay = 0.25
    for attempt in range(attempts):
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return True
        except OSError as err:
            if attempt == attempts - 1:
                _svc.telemetry_bus.record(
                    level="WARN",
                    subsystem="engine:archive",
                    message="[ARCHIVE_DELETE_FAILED] Gave up deleting a source archive file",
                    context={"path": str(path), "attempts": attempts,
                             "winerror": getattr(err, "winerror", None), "error": str(err)[:200]},
                )
                return False
            await asyncio.sleep(delay)
            delay = min(delay * 2.0, 4.0)
    return False

def refresh_archive_manifest(self, job: ArchiveJob) -> ArchiveJob | None:
    """Rebuild the archive manifest from the on-disk volume set when it grew.

    A job can be created before every volume finishes downloading; a stale
    manifest would leave later volumes unextracted and undeleted.
    """
    if not job.input_path:
        return None
    info = MultiPartDetector.detect(job.input_path)
    if not info or not info.is_multipart:
        return None
    siblings = MultiPartDetector.find_package_siblings(
        Path(job.input_path).parent, info.base_name, info.format_type)
    if len(siblings) <= len(job.part_manifest or []):
        return None
    manifest = [{"part_number": number, "path": str(path), "size": path.stat().st_size}
                for number, path in siblings]
    job.part_manifest = manifest
    job.expected_size = sum(int(entry["size"]) for entry in manifest)
    job = self.store.update_archive_job(job)
    self._archive_event("ArchiveProgress", job, reason="manifest_refreshed")
    return job

def schedule_archive_job(self, job_id: str) -> None:
    """Submit a durable archive job without blocking a transfer worker."""
    if not self._loop.is_running():
        return
    if job_id in self._archive_inflight:
        _svc.telemetry_bus.record(
            level="DEBUG",
            subsystem="engine:archive",
            message="[ARCHIVE_SCHEDULE_DEDUPED] Archive job is already in flight",
            context={"job_id": job_id},
        )
        return
    self._archive_inflight.add(job_id)
    try:
        future = asyncio.run_coroutine_threadsafe(self._enqueue_archive_job(job_id), self._loop)
    except Exception:
        self._archive_inflight.discard(job_id)
        raise
    self._archive_futures.add(future)
    future.add_done_callback(self._archive_futures.discard)

async def enqueue_archive_job(self, job_id: str) -> None:
    if self._scheduler is None:
        self._archive_inflight.discard(job_id)
        raise RuntimeError("transfer scheduler is not ready")
    job = self.store.get_archive_job(job_id)
    if not job or job.state != "queued":
        self._archive_inflight.discard(job_id)
        return
    await self._scheduler.submit(
        f"archive:{job.package_key or job.id}",
        lambda: self._run_archive_job(job_id),
        priority=0,
        dedupe_key=f"archive:{job_id}",
    )

async def reconcile_stranded_archives(self) -> None:
    """Queue archiving for any finished package that never got a job.

    Archiving is triggered by the completion of the last part. If that single
    event is missed -- a race on the task's own state, a restart between the
    last download and the trigger, an exception on the way through -- nothing
    ever retries, and the user is left with a folder of .rar files and no
    error. This sweep makes the outcome depend on the state of the world
    rather than on one event firing at the right moment.
    """
    by_package: dict[str, list[DownloadTask]] = {}
    tasks = (
        self.store.list_multipart_tasks()
        if isinstance(self.store, TaskStore)
        else self.store.list()
    )
    for candidate in tasks:
        if candidate.package_key and not is_collection_package(candidate):
            by_package.setdefault(candidate.package_key, []).append(candidate)
    if not by_package:
        return
    try:
        jobs_by_package: dict[str, list[dict[str, Any]]] = {}
        for job in self.store.list_archive_jobs():
            jobs_by_package.setdefault(str(job.get("package_key") or ""), []).append(job)
    except Exception as exc:
        _svc.telemetry_bus.record(
            level="WARN", subsystem="engine:archive",
            message=f"[ARCHIVE_RECONCILE_SKIPPED] Could not list archive jobs: {exc}",
            context={"error": str(exc)[:300]}, tier="engine")
        return
    retried = getattr(self, "_archive_retry_attempted", None)
    if retried is None:
        retried = set()
        self._archive_retry_attempted = retried
    for package_key, members in by_package.items():
        jobs = jobs_by_package.get(package_key) or []
        states = [str(job.get("state") or "") for job in jobs]
        if states:
            # A job that FAILED must not block the package forever. Observed
            # live: an archive-worker crash left a `failed` job, and every
            # later re-download of the same package skipped archiving
            # entirely because a job "already existed" -- the user saw unrar
            # as simply disabled. Only a job that is finished or still doing
            # something counts as blocking.
            if any(state not in _ARCHIVE_RETRYABLE_STATES for state in states):
                continue
            if package_key in retried:
                continue
            retried.add(package_key)
        if any(t.state != "completed" or t.integrity_state not in _INTEGRITY_PASS_STATES
               for t in members):
            continue
        if len(members) < 2:
            continue
        if all(self._is_tutorial_demo_task(t) for t in members):
            _svc.telemetry_bus.record(
                level="DEBUG",
                subsystem="engine:archive",
                message=f"[ARCHIVE_SKIPPED_DEMO] Skipping synthetic tutorial demo package {package_key}",
                context={"package_key": package_key, "parts": len(members)},
                tier="engine",
            )
            continue
        if jobs:
            # `_on_download_completed` would only find this job again and leave
            # it failed, so the once-per-session retry has to re-queue it here.
            self._retry_stranded_archive_job(jobs[-1], len(members))
            continue
        # A package that yields no job (parts already cleaned up, extraction left to the
        # user) would otherwise be offered again on every sweep.
        attempt = f"{package_key}|{','.join(sorted(t.id for t in members))}"
        if attempt in retried:
            continue
        retried.add(attempt)
        _svc.telemetry_bus.record(
            level="WARNING",
            subsystem="engine:archive",
            message=(
                f"[ARCHIVE_RECONCILED] Package {package_key} finished with no archive job; "
                f"queueing it now ({len(members)} parts)"
            ),
            context={"package_key": package_key, "parts": len(members)},
            tier="engine",
        )
        await self._on_download_completed(members[-1])

def retry_stranded_archive_job(self, job: dict[str, Any], parts: int) -> None:
    """Re-queue a failed or canceled package job once per session, unless only the user can fix it."""
    job_id, package_key = str(job.get("id") or ""), job.get("package_key")
    error = str(job.get("error") or "")
    context = {"job_id": job_id, "package_key": package_key, "state": job.get("state"),
               "error": error[:300], "parts": parts}
    if job.get("state") == "failed" and error.casefold().startswith(_ARCHIVE_USER_FAILURE_PREFIXES):
        _svc.telemetry_bus.record(
            level="WARN", subsystem="engine:archive",
            message=(f"[ARCHIVE_LEFT_FOR_USER] Package {package_key} is not re-extracted automatically: "
                     f"{error}"),
            context=context, tier="engine")
        return
    queued = self.store.transition_archive_job(job_id, "queued", recovery_reason="reconciled_retry")
    _svc.telemetry_bus.record(
        level="WARN", subsystem="engine:archive",
        message=(f"[ARCHIVE_RECONCILED_RETRY] Package {package_key}'s {job.get('state')} extraction "
                 f"is queued again ({parts} parts)"),
        context=context, tier="engine")
    self._archive_controls.pop(job_id, None)
    self._archive_event("ArchiveQueued", queued, reason="reconciled_retry")
    self._schedule_archive_job(job_id)

def is_tutorial_demo_task(task: DownloadTask) -> bool:
    """Identify ephemeral local tutorial showcase downloads (synthetic non-extractable RAR bytes)."""
    url = str(getattr(task, "source_url", "") or "")
    if "127.0.0.1:" in url and ("/files/MossDL-Showcase-Pack." in url or "/media/MossDL-4K-Tour-Clip.mp4" in url):
        return True
    dest = str(getattr(task, "destination", "") or "").replace("\\", "/").lower()
    return "/tutorial-demo" in dest

async def on_download_completed(self, task: DownloadTask) -> None:
    """Create at most one archive job for every completed multipart package."""
    rebuilt = await missing_volumes.rebuild(self, task)
    if str(task.display_name or "").lower().endswith(".par2"):
        self._retry_archives_after_par2(task)
        if rebuilt is None:
            return
        task = rebuilt  # The set is complete now: unpack it like any other.
    is_collection = is_collection_package(task)
    if task.package_key and not is_collection:
        if self._is_tutorial_demo_task(task):
            return
        # Use the in-hand task for ITS OWN state. The caller transitions it to
        # `completed` immediately before calling us, and re-reading it from the
        # store raced that write: the last part could fail its own gate check,
        # and since no later event re-triggers the sweep, the whole package was
        # left unarchived. Observed live: three parts completed, zero archive
        # jobs, and no log line saying why.
        raw_pkg_tasks = (
            self.store.list_by_package_key(task.package_key)
            if isinstance(self.store, TaskStore)
            else [t for t in self.store.list() if t.package_key == task.package_key]
        )
        package_tasks = [t if t.id != task.id else task for t in raw_pkg_tasks]
        if not any(t.id == task.id for t in package_tasks):
            package_tasks.append(task)
        if task.package_part_count and len(package_tasks) < task.package_part_count:
            self._log_task(task, "debug", "archive",
                           f"[ARCHIVE_DEFERRED_MISSING_PARTS] {len(package_tasks)} of "
                           f"{task.package_part_count} part tasks present; waiting",
                           {"package_key": task.package_key, "present": len(package_tasks),
                            "expected": task.package_part_count})
            return
        # `size_verified` is a legitimate pass here: most file hosts publish no
        # checksum, so requiring content proof would block extraction for every
        # such package. The extractor's own CRC is the content check in that
        # case -- which is exactly how a corrupt volume gets caught.
        pending = [t for t in package_tasks
                   if t.state != "completed" or t.integrity_state not in _INTEGRITY_PASS_STATES]
        if pending:
            # Never silent: this return is why a finished package can sit with
            # no archive job, and the log has to say so.
            self._log_task(task, "debug", "archive",
                           f"[ARCHIVE_DEFERRED_INCOMPLETE_PACKAGE] waiting on "
                           f"{len(pending)} of {len(package_tasks)} part(s)",
                           {"package_key": task.package_key,
                            "waiting_on": [(t.package_part_number, t.state, t.integrity_state)
                                           for t in pending][:8]})
            return

    packages: dict[str, tuple[Any, list[Path]]] = {}
    single_archives: dict[str, tuple[str, str, Path]] = {}
    for item in task.resolved:
        rel = item.relative_path or item.display_name or ""
        if item.relative_path and item.display_name and Path(item.relative_path).name != item.display_name:
            rel = str(Path(item.relative_path) / item.display_name)
        candidate = (Path(task.destination).resolve() / rel).resolve()
        destination = Path(task.destination).resolve()
        if candidate != destination and destination not in candidate.parents:
            self._log_task(task, "warning", "archive",
                           "[ARCHIVE_ITEM_OUTSIDE_DESTINATION] A downloaded item resolves outside the "
                           "download folder; it is not considered for extraction",
                           {"item": rel, "destination": str(destination), "resolved": str(candidate)})
            continue
        info = MultiPartDetector.detect(candidate.name)
        if not info:
            single = MultiPartDetector.detect_single_archive(candidate.name)
            if not single:
                self._log_task(task, "debug", "archive",
                               "[ARCHIVE_ITEM_NOT_ARCHIVE] Item is not a supported archive",
                               {"item": candidate.name})
                continue
            base_name, single_format = single
            # Defer legacy multi-part header files (.rar with .r00 siblings, .zip with .z01 siblings)
            if single_format == "rar" and len(MultiPartDetector.find_package_siblings(candidate.parent, base_name, "numbered_rar")) > 1:
                self._log_task(task, "debug", "archive",
                               "[ARCHIVE_DEFERRED_NUMBERED_RAR] Found numbered .rXX siblings; deferring to multi-part path",
                               {"item": candidate.name})
                continue
            if single_format == "zip" and len(MultiPartDetector.find_package_siblings(candidate.parent, base_name, "multipart_zip")) > 1:
                self._log_task(task, "debug", "archive",
                               "[ARCHIVE_DEFERRED_MULTIPART_ZIP] Found .zXX siblings; deferring to multi-part path",
                               {"item": candidate.name})
                continue
            if not candidate.is_file():
                self._log_task(task, "warning", "archive",
                               "[ARCHIVE_SINGLE_MISSING] Single archive file missing on disk after completion",
                               {"item": candidate.name, "path": str(candidate)})
                continue
            single_key = f"single:{task.id}:{candidate.name}"
            single_archives.setdefault(single_key, (base_name, single_format, candidate))
            continue
        complete, parts = MultiPartDetector.is_package_complete(candidate.parent, info.base_name, info.format_type)
        if complete and len(parts) > 1:
            pkg_key = (None if is_collection else task.package_key) or self._archive_package_key(task, candidate, info)
            packages.setdefault(pkg_key, (info, parts))
        elif not complete and parts:
            # Never a silent skip. An incomplete volume set can never be
            # extracted and only the user can resolve it; reporting nothing
            # here left the parts that DID land sitting on screen as finished
            # downloads, with no indication the package was unusable.
            self._report_incomplete_package(task, candidate, info)

    for package_key, (info, parts) in packages.items():
        first = parts[0]
        pkg_tasks = [t for t in self.store.list() if t.package_key == package_key] if package_key else [task]
        if not pkg_tasks:
            pkg_tasks = [task]
        subfolder_on = self._package_subfolder_enabled(pkg_tasks)
        out_path = archive_policy.resolve_extract_output_dir(
            first.parent,
            info.base_name,
            extract_root=self._extract_root_path(pkg_tasks),
            subfolder_enabled=subfolder_on,
            already_in_folder=self._already_in_package_folder,
            folder_name_fn=self._package_folder_name,
        )
        if subfolder_on and out_path != first.parent.resolve(strict=False):
            out_path = archive_policy.unique_extract_dir(out_path)
        output_directory = str(out_path)
        manifest = [{"part_number": number, "path": str(path), "size": path.stat().st_size}
                    for number, path in MultiPartDetector.find_package_siblings(first.parent, info.base_name, info.format_type)]
        expected_size = sum(int(part["size"]) for part in manifest)

        auto_extract = self._auto_extract_enabled(pkg_tasks)
        if auto_extract is False:
            # One question for the set, also when its parts are reported one after another once all are there.
            asked_for = min(t.id for t in pkg_tasks)
            self.events.emit(
                "ArchiveChoiceRequired",
                asked_for,
                {
                    "task_id": asked_for,
                    "input_path": str(first),
                    "output_directory": output_directory,
                    "expected_size": expected_size,
                    "package_key": package_key,
                },
                dedupe_key=f"archive_choice:{asked_for}:{package_key}",
            )
            continue

        # Multi-part archives (e.g. .part01.rar, .r00, .z01/.zip, and split .7z.001/.zip.001/.tar.*.001)
        # extract directly via archive-worker's first-party `mossdl-archive` engine.
        # Only non-archive split binaries (e.g. .iso.001, .mkv.001) use BinaryPartJoiner.
        operation = "join_verify"
        if self.archive_backend.available() and (
            info.format_type in {"part_archive", "numbered_rar", "multipart_zip"}
            or (
                info.format_type == "split_binary"
                and MultiPartDetector.is_zero_copy_split_archive(info.base_name)
            )
        ):
            operation = "extract"
        job = ArchiveJob(
            id=str(uuid4()), task_id=task.package_leader_id or task.id, input_path=str(first), output_directory=output_directory,
            format=info.format_type, password_ref=task.password_ref,
            policy=self.resources.policy.to_dict(), state="queued", package_key=package_key,
            operation=operation, part_manifest=manifest, expected_size=expected_size,
        )
        persisted, created = self.store.insert_or_get_archive_job(job)
        if created:
            self._archive_event("ArchiveQueued", persisted)
        if persisted.state == "queued":
            self._schedule_archive_job(persisted.id)
        elif not created:
            # A job for this package already exists and is not waiting to run:
            # finished, running, or failed and waiting for the user's retry.
            self._log_task(task, "info", "archive",
                           f"[ARCHIVE_JOB_EXISTS] Package already has a {persisted.state} archive job; "
                           "not starting another",
                           {"job_id": persisted.id, "package_key": package_key, "state": persisted.state,
                            "error": persisted.error})

    for single_key, (base_name, single_format, candidate) in single_archives.items():
        if not self._auto_extract_enabled([task]):
            self._log_task(task, "info", "archive",
                           "[ARCHIVE_AUTO_EXTRACT_DISABLED] Skipping automatic extraction because autoExtractArchives is disabled",
                           {"item": candidate.name, "format": single_format})
            continue
        if not self.archive_backend.available():
            self._log_task(task, "warning", "archive",
                           "[ARCHIVE_BACKEND_UNAVAILABLE] archive-worker is unavailable; cannot auto-extract single archive",
                           {"item": candidate.name, "format": single_format})
            continue
        single_subfolder_on = self._package_subfolder_enabled([task])
        single_out = archive_policy.resolve_extract_output_dir(
            candidate.parent,
            base_name,
            extract_root=self._extract_root_path([task]),
            subfolder_enabled=single_subfolder_on,
            already_in_folder=self._already_in_package_folder,
            folder_name_fn=self._package_folder_name,
        )
        if single_subfolder_on and single_out != candidate.parent.resolve(strict=False):
            single_out = archive_policy.unique_extract_dir(single_out)
        output_directory = str(single_out)
        size_bytes = candidate.stat().st_size
        manifest = [{"part_number": 1, "path": str(candidate), "size": size_bytes}]
        job = ArchiveJob(
            id=str(uuid4()), task_id=task.id, input_path=str(candidate), output_directory=output_directory,
            format=single_format, password_ref=task.password_ref,
            policy=self.resources.policy.to_dict(), state="queued", package_key=single_key,
            operation="extract", part_manifest=manifest, expected_size=size_bytes,
        )
        persisted, created = self.store.insert_or_get_archive_job(job)
        if created:
            self._archive_event("ArchiveQueued", persisted)
        if persisted.state == "queued":
            self._schedule_archive_job(persisted.id)
        elif not created:
            self._log_task(task, "info", "archive",
                           f"[ARCHIVE_JOB_EXISTS] Archive already has a {persisted.state} job; not starting another",
                           {"job_id": persisted.id, "package_key": single_key, "state": persisted.state,
                            "error": persisted.error})

async def repair_archive_parts(self, job: ArchiveJob, source: Path, control: _TaskControl,
                                damage: Exception | None = None) -> bool:
    """Repair an archive's volumes from PAR2 files beside it. True when something was repaired."""
    if not isinstance(self.archive_backend, ArchiveBackend):
        return False

    def progress(detail: dict[str, Any]) -> None:
        current = self.store.get_archive_job(job.id)
        if current:
            self._archive_event("ArchiveProgress", current, reason="repairing", extra={**detail, "repairing": True})

    try:
        report = await asyncio.to_thread(
            self.archive_backend.repair, source, control, job_id=job.id, progress_detail=progress)
    except DownloadCanceled:
        raise
    except Exception as exc:
        # Checking is a bonus: without it the job goes on, or fails for its own reason.
        report = {"status": "unusable", "reason": str(exc)[:300]}
    status = report.get("status")
    _svc.telemetry_bus.record(
        level="WARN" if status in {"unrepairable", "unusable"} else "INFO", subsystem="engine:archive",
        message=f"[ARCHIVE_PAR2_{str(status).upper()}] {report.get('reason') or source.name}",
        context={"job_id": job.id, "error": str(damage or "")[:300], **report}, tier="engine")
    if status == "unrepairable":
        raise ValueError(f"{damage or 'the parts are damaged'} (PAR2 repair: {report.get('reason')})") from damage
    if owner := self._archive_stage_target(job):
        for name in report.get("created_files") or []:
            self._record_task_file(owner, source.parent / name, created=True)
    return status == "repaired"

async def rebuild_after_failure(self, task: DownloadTask) -> None:
    """The last volume of a set failed; PAR2 files that are already here may replace it."""
    rebuilt = await missing_volumes.rebuild(self, task)
    if rebuilt is not None:
        await self._on_download_completed(rebuilt)

def retry_archives_after_par2(self, task: DownloadTask) -> None:
    """A PAR2 file that lands after an extraction failed gives that extraction another chance."""
    folder, name = Path(task.destination), str(task.display_name or "")
    siblings = [t for t in self.store.list() if str(t.display_name or "").lower().endswith(".par2")
                and t.id != task.id and path_key(t.destination) == path_key(folder)]
    if any(t.state not in {"completed", "failed", "canceled"} for t in siblings):
        self._log_task(task, "debug", "archive", "[ARCHIVE_PAR2_WAITING] More PAR2 files are still downloading", {})
        return
    base = missing_volumes.par2_base(name)
    for job in self.store.list_archive_jobs():
        source = Path(str(job.get("input_path") or ""))
        if job.get("state") == "failed" and path_key(source.parent) == path_key(folder) and source.name.casefold().startswith(base):
            self._retry_stranded_archive_job(job, len(json.loads(job.get("part_manifest_json") or "[]")))

async def run_archive_job(self, job_id: str) -> None:
    job = self.store.get_archive_job(job_id)
    if not job or job.state in {"completed", "failed", "canceled"}:
        return
    permit = False
    control = self._archive_controls.setdefault(job_id, _TaskControl())
    try:
        job = self.store.transition_archive_job(job.id, "running")
        self._archive_event("ArchiveStarted", job)
        # Refresh the manifest from disk at execution time: the job may have
        # been created before every volume finished downloading, and a stale
        # manifest would leave later volumes unextracted and undeleted.
        refreshed = self._refresh_archive_manifest(job)
        if refreshed is not None:
            job = refreshed
        await self.resources.active_segments.acquire()
        permit = True
        parts = [Path(entry["path"]) for entry in job.part_manifest]
        if job.operation == "join_verify" and job.format == "split_binary":
            info = MultiPartDetector.detect(parts[0].name)
            if not info:
                raise ValueError("multipart manifest no longer matches its source")
            output = parts[0].parent / info.base_name
            # Joined parts carry no checksum of their own, so PAR2 files are the only damage check.
            await self._repair_archive_parts(job, parts[0], control)
            last_progress = [0]

            def progress(done: int, _total: int) -> None:
                if done - last_progress[0] < 1024 * 1024 and done != job.expected_size:
                    return
                last_progress[0] = done
                current = self.store.get_archive_job(job.id)
                if not current or current.state != "running":
                    return
                current.progress_bytes = done
                updated = self.store.update_archive_job(current)
                self._archive_event("ArchiveProgress", updated)

            joined, digest, observed_size = await asyncio.to_thread(
                BinaryPartJoiner.join, parts, output, 1024 * 1024, progress, False)
            job = self.store.get_archive_job(job.id) or job
            job.progress_bytes = observed_size
            job.observed_size = observed_size
            job.observed_digest = digest
            job.staging_path = str(joined)
            if job.expected_size is not None and observed_size != job.expected_size:
                if joined.exists():
                    joined.unlink()
                raise ValueError("joined package size does not match its manifest")
            if job.expected_digest and digest.casefold() != job.expected_digest.casefold():
                if joined.exists():
                    joined.unlink()
                raise ValueError("joined package digest does not match its manifest")
            if os.path.lexists(output) and not (
                output.is_file() and output.stat().st_size == observed_size
                and await asyncio.to_thread(file_digest, output) == digest
            ):
                output = free_path(output)
            os.replace(joined, output)
            if job.task_id and (join_task := self.store.get(job.task_id)):
                self._record_task_file(join_task, output, created=True)
            job = self.store.update_archive_job(job)
        elif job.operation == "extract":
            source = Path(job.input_path).expanduser().resolve(strict=True)
            if not source.is_file():
                raise ValueError("archive input must be a file")
            output = Path(job.output_directory).expanduser()
            if not output.is_absolute():
                raise ValueError("archive output directory must be absolute")
            if output.exists() and output.is_symlink():
                raise ValueError("archive output directory cannot be a symlink")
            validated = validate_directory(str(output), self.data_dir, create=True)
            if not validated.get("valid"):
                raise ValueError(str(validated.get("error", "invalid archive output directory")))
            output = Path(str(validated["path"])).resolve()
            job = self.store.transition_archive_job(job.id, "extracting")
            self._archive_event("ArchiveProgress", job, reason="extraction_started")
            if job.password_ref:
                password = self.secrets.resolve_operation(job.password_ref)
                if not password:
                    raise NeedsUser("archive password is required", action="archive_password")
                del password
            # Recovery fast-path: a crash after a fully promoted extraction
            # (worker sentinel present) but before source cleanup leaves the
            # payload in place. A crash mid-promote must NOT take this path:
            # the worker promote is resumable, so re-extract instead of
            # deleting sources for a partial payload.
            recovered_sentinel = completion_sentinel_path(output, job.id)
            if (
                job.recovery_reason == "application_restart"
                and recovered_sentinel.is_file()
                and self._archive_produced_files(output, job)
            ):
                result = {"output_directory": str(output), "bytes": 0, "files": 0}
                fresh_extract = False
            else:
                fresh_extract = True
                extracting_id = job.id

                last_persist = [0.0]

                def extraction_progress(staged_bytes: int) -> None:
                    # Fallback callback for external 7z.exe polling.
                    current = self.store.get_archive_job(extracting_id)
                    if not current or current.state != "extracting":
                        return
                    current.progress_bytes = staged_bytes
                    self._archive_event("ArchiveProgress", self.store.update_archive_job(current),
                                        reason="extracting")

                def extraction_progress_detail(detail: dict[str, Any]) -> None:
                    # Real-time ~150 ms stream from archive-worker's atomic counters.
                    current = self.store.get_archive_job(extracting_id)
                    if not current or current.state != "extracting":
                        return
                    extracted = int(detail.get("extracted_bytes") or 0)
                    current.progress_bytes = extracted
                    now = time.monotonic()
                    if now - last_persist[0] >= 1.5:
                        last_persist[0] = now
                        current = self.store.update_archive_job(current)
                    self._archive_event(
                        "ArchiveProgress",
                        current,
                        reason="extracting",
                        extra=detail,
                    )

                extract_kwargs: dict[str, Any] = {
                    "job_id": job.id,
                    "progress": extraction_progress,
                }
                if isinstance(self.archive_backend, ArchiveBackend):
                    extract_kwargs["progress_detail"] = extraction_progress_detail
                async def extract() -> Any:
                    return await asyncio.to_thread(
                        self.archive_backend.extract, source, output, job.password_ref, job.policy, control,
                        **extract_kwargs)

                try:
                    result = await extract()
                except (NeedsUser, DownloadCanceled, ArchiveNoSpace, ArchiveStalled):
                    raise
                except Exception as damage:
                    if not await self._repair_archive_parts(job, source, control, damage):
                        raise
                    job = self.store.get_archive_job(job.id) or job
                    job = self._refresh_archive_manifest(job) or job
                    result = await extract()
            if not isinstance(result, dict):
                raise ValueError("archive worker returned an invalid result")
            reported_output = result.get("output_directory")
            if reported_output and Path(str(reported_output)).expanduser().resolve() != output:
                raise ValueError("archive worker returned an unexpected output directory")
            observed_size = int(result.get("bytes", 0))
            observed_files = int(result.get("files", 0))
            policy = job.policy or {}
            if observed_size < 0 or observed_files < 0:
                raise ValueError("archive worker returned negative output metrics")
            if observed_size > int(policy.get("archive_max_output_bytes", 500 * 1024**3)):
                raise ValueError("archive output exceeds configured byte limit")
            if observed_files > int(policy.get("archive_max_file_count", 100_000)):
                raise ValueError("archive output exceeds configured file-count limit")
            if not output.exists() or not output.is_dir():
                raise ValueError("archive worker did not produce the approved output directory")
            job.output_directory = str(output)
            job.progress_bytes = observed_size
            job.observed_size = observed_size
            job = self.store.update_archive_job(job)
            self._archive_event("ArchiveProgress", job)
        else:
            observed_size = sum(path.stat().st_size for path in parts)
            job.progress_bytes = observed_size
            job.observed_size = observed_size
            job = self.store.update_archive_job(job)

        job = self.store.transition_archive_job(job.id, "verifying")
        self._archive_event("ArchiveVerifying", job)
        if job.operation != "extract" and job.expected_size is not None and job.observed_size != job.expected_size:
            raise ValueError("archive package integrity size mismatch")
        if job.expected_digest and job.observed_digest and job.observed_digest.casefold() != job.expected_digest.casefold():
            raise ValueError("archive package integrity digest mismatch")
        job_tasks: list[DownloadTask] = []
        if job.package_key:
            job_tasks = [t for t in self.store.list() if t.package_key == job.package_key]
        if not job_tasks and job.task_id:
            owner = self.store.get(job.task_id)
            if owner is not None:
                job_tasks = [owner]
        should_delete_parts = self._delete_archives_after_extract_enabled(job_tasks)
        if job.operation == "extract":
            # Verify payload presence AND completeness before any source
            # deletion: the worker's self-reported bytes/files must be backed
            # by real, non-staging files on disk plus its completion sentinel.
            produced_files = self._archive_produced_files(output, job)
            if not produced_files:
                raise ValueError("archive extraction produced no verified output files")
            produced_bytes = sum(path.stat().st_size for path in produced_files if path.is_file())
            if observed_size > 0 and produced_bytes < observed_size:
                raise ValueError(
                    f"archive extraction payload is smaller than reported "
                    f"({produced_bytes} < {observed_size})")
            sentinel = completion_sentinel_path(output, job.id)
            if fresh_extract and not sentinel.is_file():
                raise ValueError("archive worker completion sentinel is missing")
            if should_delete_parts:
                # Durable cleanup intent: only after this point may sources be deleted.
                job = self.store.transition_archive_job(job.id, "cleanup_pending")
                self._archive_event("ArchiveCleanupPending", job)
                deleted_count = await self._cleanup_archive_sources(job)
                if deleted_count is None:
                    # Sources are still locked; stay in cleanup_pending so boot
                    # recovery retries the delete instead of reporting success.
                    self._archive_event("ArchiveProgress", job, reason="cleanup_blocked")
                    return
                _svc.telemetry_bus.record(
                    level="INFO",
                    subsystem="engine:archive",
                    message=f"[ARCHIVE_PARTS_CLEANED] Cleaned up {deleted_count} source archive files after extraction",
                    context={"job_id": job.id, "deleted_count": deleted_count},
                    tier="engine",
                )
            else:
                deleted_count = 0
                _svc.telemetry_bus.record(
                    level="INFO",
                    subsystem="engine:archive",
                    message="[ARCHIVE_PARTS_KEPT] Skipping source archive deletion because deleteArchivesAfterExtract is disabled",
                    context={"job_id": job.id, "package_key": job.package_key},
                    tier="engine",
                )
            # The sentinel only exists to prove a crash happened AFTER a full
            # extract but BEFORE cleanup. Extraction is verified and cleanup
            # is done (or intentionally skipped), so remove it now.
            try:
                sentinel.unlink(missing_ok=True)
            except OSError as exc:
                _svc.telemetry_bus.record(
                    level="DEBUG",
                    subsystem="engine:archive",
                    message=f"[ARCHIVE_SENTINEL_KEPT] Could not remove completion sentinel: {exc}",
                    context={"job_id": job.id, "sentinel": str(sentinel)},
                    tier="engine",
                )
        elif job.operation == "join_verify" and job.format == "split_binary" and should_delete_parts:
            job = self.store.transition_archive_job(job.id, "cleanup_pending")
            self._archive_event("ArchiveCleanupPending", job)
            deleted_count = await self._cleanup_archive_sources(job)
            if deleted_count is None:
                self._archive_event("ArchiveProgress", job, reason="cleanup_blocked")
                return
            _svc.telemetry_bus.record(
                level="INFO",
                subsystem="engine:archive",
                message=f"[ARCHIVE_PARTS_CLEANED] Cleaned up {deleted_count} split binary part files after join",
                context={"job_id": job.id, "deleted_count": deleted_count},
                tier="engine",
            )
        else:
            deleted_count = 0
            if job.operation == "join_verify" and job.format == "split_binary":
                _svc.telemetry_bus.record(
                    level="INFO",
                    subsystem="engine:archive",
                    message="[ARCHIVE_PARTS_KEPT] Skipping split part deletion because deleteArchivesAfterExtract is disabled",
                    context={"job_id": job.id, "package_key": job.package_key},
                    tier="engine",
                )
        remember_flag = self.__dict__.setdefault("_archive_remember_origin", {}).pop(job.id, False)
        if remember_flag and job.password_ref:
            from .archive_passwords import origin_for_task, save_origin_password
            origin = origin_for_task(self.store.get(job.task_id) if job.task_id else None)
            if origin:
                save_origin_password(self.store, self.secrets, origin, job.password_ref)
        job = self.store.transition_archive_job(job.id, "completed")
        self._archive_event("ArchiveCompleted", job)
        self._apply_archive_cleanup_result(job, deleted_count)
    except DownloadCanceled:
        self.__dict__.setdefault("_archive_remember_origin", {}).pop(job_id, None)
        current = self.store.get_archive_job(job_id)
        if current and current.state in {"running", "extracting", "verifying", "cleanup_pending"}:
            job = self.store.transition_archive_job(job_id, "canceled", error="archive job canceled")
            self._archive_event("ArchiveCanceled", job)
    except NeedsUser as exc:
        current = self.store.get_archive_job(job_id)
        self.__dict__.setdefault("_archive_remember_origin", {}).pop(job_id, None)
        if current and current.state in {"running", "extracting", "verifying", "cleanup_pending"}:
            reason = exc.action
            message = str(exc)
            if exc.action == "archive_password":
                probed = self.__dict__.setdefault("_archive_auto_probed", set())
                auto_enabled = bool(self._ui_settings().get("general", {}).get("autoTrySitePasswords", False))
                if auto_enabled and (current.id, current.revision) not in probed and "source" in locals():
                    from .archive_passwords import auto_probe_password
                    matched_ref = await asyncio.to_thread(
                        auto_probe_password,
                        self.archive_backend,
                        self.store,
                        self.secrets,
                        current,
                        str(source),
                        already_failed_ref=current.password_ref,
                    )
                    if matched_ref:
                        queued = self.store.transition_archive_job(
                            current.id,
                            "queued",
                            expected_revision=current.revision,
                            password_ref=matched_ref,
                            recovery_reason="auto_site_password",
                        )
                        probed.add((queued.id, queued.revision))
                        self._archive_event("ArchiveQueued", queued, reason="auto_site_password")
                        self._schedule_archive_job(queued.id)
                        return
                    probed.add((current.id, current.revision))
                wrong = message == "archive password is incorrect"
                reason = "wrong_password" if wrong else "password_required"
                message = "archive password is incorrect" if wrong else "archive password is required"
            job = self.store.transition_archive_job(job_id, "needs_user", error=message, recovery_reason=reason)
            self._archive_event("ArchiveNeedsUser", job, reason=getattr(exc, "action", "user_action"))
    except Exception as exc:
        current = self.store.get_archive_job(job_id)
        self.__dict__.setdefault("_archive_remember_origin", {}).pop(job_id, None)
        if current and current.state in {"running", "extracting", "verifying", "cleanup_pending"}:
            job = self.store.transition_archive_job(job_id, "failed", error=str(exc)[:500])
            self._archive_event("ArchiveFailed", job, reason=job.error)
        else:
            _svc.telemetry_bus.record(
                level="WARN",
                subsystem="engine:archive",
                message="[ARCHIVE_FAILURE_NOT_TRANSITIONED] Archive job failed in a state that cannot transition",
                context={"job_id": job_id, "state": current.state if current else None,
                         "error": str(exc)[:300]},
            )
    finally:
        if permit:
            self.resources.active_segments.release()
        self._archive_controls.pop(job_id, None)
        self._archive_inflight.discard(job_id)

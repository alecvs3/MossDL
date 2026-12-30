"""RPC handlers for the tasks domain (extracted from EngineService._dispatch_internal)."""
from __future__ import annotations

from typing import Any
from .. import critical_trace
from .. import duplicates
from .. import multipart_gate
from .. import other_hosts
from .. import page_visit
from .. import recycle_bin
from .. import rust_handover
from .. import task_stops
from .. import title_scorer as _title_scorer
from ..capture import redacted_url
from ..db import TaskStore
from ..file_ownership import free_path
from ..file_ownership import path_key
from ..file_types import is_file_link
from ..host_control import host_control
from ..models import DownloadTask
from ..paths import effective_directory
from ..reliability import RetryPolicy
from ..reliability import classify_failure
from ..reliability import decide_retry
from ..reliability import verify_file
from ..service_common import _RUNNING_TASK_STATES
from ..service_common import _TERMINAL_TASK_STATES
from ..service_common import _TaskControl
from ..service_common import _normalize_input_url
from ..service_common import _waits_for_free_limit
from ..telemetry import telemetry_bus
from ..url_cleanup import strip_tracking_params
from pathlib import Path
from urllib.parse import urlsplit
import asyncio
import hashlib
import os
import time

METHODS: tuple[str, ...] = (
    "export_unfinished_bundle",
    "import_unfinished_bundle",
    "find_missing_tasks",
    "delete_missing_tasks",
    "check_destination_collision",
    "list_tasks",
    "task_status",
    "task_transitions",
    "task_heartbeat",
    "task_recover",
    "export_definitions",
    "import_definitions",
    "list_queues",
    "save_queue",
    "delete_queue",
    "pause_queue",
    "resume_queue",
    "pause_engine",
    "resume_engine",
    "tasks_pause_all",
    "tasks_resume_all",
    "tasks_stop_all",
    "retry_decision",
    "classify_failure",
    "verify_download",
    "clear_completed_tasks",
    "add_task",
    "duplicate_tasks",
    "remove_duplicate_tasks",
    "use_as_other_host",
    "download_task",
    "pause_task",
    "resume_task",
    "set_task_options",
    "retry_task",
    "retry_failed",
    "switch_task_host",
    "hosts_refusing",
    "cancel_task",
    "delete_task",
    "resolve_task_for_rust",
)


def handle(self: Any, method: str, params: dict[str, Any]) -> Any:
    if method == "resolve_task_for_rust":
        from ..resolve_for_rust import resolve_task_for_rust
        return resolve_task_for_rust(self, params)
    if method == "export_unfinished_bundle":
        from ..portable_part import export_unfinished_bundle
        task = self.store.get(str(params.get("task_id") or ""))
        if not task:
            raise KeyError("task not found")
        bundle_path = Path(str(params.get("bundle_path") or "")).expanduser()
        part_path = Path(str(params.get("part_path") or "")) if params.get("part_path") else (Path(task.destination) / f"{task.display_name or 'download'}.part")
        journal_path = Path(str(params.get("journal_path") or "")) if params.get("journal_path") else part_path.with_name(part_path.name + ".ranges.json")
        out = export_unfinished_bundle(
            part_path, journal_path,
            {"url": task.source_url, "display_name": task.display_name, "size": task.size, "category": task.category},
            bundle_path,
        )
        return {"bundle_path": str(out)}
    if method == "import_unfinished_bundle":
        from ..portable_part import import_unfinished_bundle
        bundle_path = Path(str(params.get("bundle_path") or "")).expanduser()
        dest_dir = Path(effective_directory(params.get("destination") or self.store.get_setting("download_directory", str(self.data_dir / "downloads")), self.data_dir, create=True))
        return import_unfinished_bundle(bundle_path, dest_dir, str(params.get("filename") or "download"))
    if method == "find_missing_tasks":
        checked = 0
        missing_ids: list[str] = []
        for t in self.store.list():
            if t.state != "completed":
                continue
            checked += 1
            p = self._completed_task_primary_path(t)
            if p is not None and p.parent.is_dir() and not p.exists():
                missing_ids.append(t.id)
        return {"missing_ids": missing_ids, "checked": checked}
    if method == "delete_missing_tasks":
        requested = set(str(x) for x in params.get("ids", [])) if isinstance(params.get("ids"), list) else None
        deleted_ids: list[str] = []
        skipped: list[dict[str, str]] = []
        for t in self.store.list():
            if t.state != "completed":
                continue
            if requested is not None and t.id not in requested:
                continue
            p = self._completed_task_primary_path(t)
            if p is None or not p.parent.is_dir() or p.exists():
                skipped.append({"id": t.id, "reason": "file not confirmed missing"})
                continue
            self.store.delete(t.id)
            self.events.emit("TaskDeleted", t.id, {"id": t.id})
            deleted_ids.append(t.id)
        return {"affected_ids": deleted_ids, "skipped": skipped, "deleted_count": len(deleted_ids)}
    if method == "check_destination_collision":
        dest_str = str(params.get("destination") or "").strip()
        filename = str(params.get("filename") or "").strip()
        items = params.get("items") or []
        if not dest_str or not filename:
            return {"exists": False, "primary_exists": False, "suggested_name": None, "existing_items": []}
        dest = Path(dest_str).resolve()
        target = (dest / filename).resolve()
        primary_exists = target.exists()
        existing_items = []
        for it in items:
            if it and isinstance(it, str):
                cand = (dest / it).resolve()
                if cand.exists():
                    existing_items.append(it)
        exists = primary_exists or len(existing_items) > 0
        suggested_name = None
        if exists:
            stem = target.stem
            suffix = target.suffix
            counter = 1
            while counter < 1000:
                candidate = dest / f"{stem} ({counter}){suffix}"
                if not candidate.exists():
                    suggested_name = f"{stem} ({counter}){suffix}"
                    break
                counter += 1
        return {
            "exists": exists,
            "primary_exists": primary_exists,
            "path": str(target),
            "size": target.stat().st_size if primary_exists and target.is_file() else None,
            "existing_items": existing_items,
            "suggested_name": suggested_name,
        }
    if method == "list_tasks":
        return [self._task_public(task) for task in self.store.list()]
    if method == "task_status":
        task = self.store.get(params["id"])
        if not task:
            raise KeyError("task not found")
        return self._task_public(task)
    if method == "task_transitions":
        if not self.store.get(params["id"]):
            raise KeyError("task not found")
        return self.store.list_transitions(params["id"], int(params.get("limit", 200)))
    if method == "task_heartbeat":
        return {"updated": self.store.heartbeat_task(params["id"], params.get("lease_id"))}
    if method == "task_recover":
        task = self.store.get(params["id"])
        if not task:
            raise KeyError("task not found")
        self._assert_task_not_terminal(task)
        previous = task.state
        task.state, task.error, task.recovery_reason = "queued", None, params.get("reason", "manual_recovery")
        task.lease_id, task.heartbeat_at = None, None
        self.store.save_with_event(task, "TaskRecovered", {"reason": task.recovery_reason}, from_state=previous)
        return task.to_dict()
    if method == "export_definitions":
        return {"version": 1, "queues": self.store.list_queues(), "tasks": [
                    {"source_url": task.source_url, "destination": task.destination, "display_name": task.display_name,
                     "password_ref": task.password_ref, "priority": task.priority, "queue_id": task.queue_id,
                     "queue_order": task.queue_order, "scheduled_at": task.scheduled_at, "category": task.category,
                     "duplicate_strategy": task.duplicate_strategy, "alternate_urls": task.alternate_urls,
                     "request_headers": task.request_headers, "referrer": task.referrer,
                     "browser_context": task.browser_context,
                     "selected_item_ids": task.selected_item_ids} for task in self.store.list()]}
    if method == "import_definitions":
        imported = []
        for queue in params.get("queues", []):
            if queue.get("id") and queue.get("id") != "default":
                self.store.save_queue(queue)
        for definition in params.get("tasks", []):
            imported.append(self.dispatch("add_task", definition))
        imported_tasks = [self.store.get(item["id"]) for item in imported if item.get("id")]
        pkg_map: dict[str, list[DownloadTask]] = {}
        for t in imported_tasks:
            if t:
                is_mp, pkey, pnum = self._task_multipart_info(t)
                if is_mp and pkey:
                    pkg_map.setdefault(pkey, []).append(t)
        for pkey, ptasks in pkg_map.items():
            part1 = next((t for t in ptasks if self._task_multipart_info(t)[2] == 1), None)
            if part1 and part1.state not in {"downloading", "verifying", "postprocessing", "completed"}:
                for other in ptasks:
                    if self._task_multipart_info(other)[2] > 1 and other.state == "queued":
                        other.state = "pending_probe"
                        self.store.save(other)
        return {"imported": imported}
    if method == "list_queues":
        return self.store.list_queues()
    if method == "save_queue":
        queue = dict(params)
        if not queue.get("id"):
            raise ValueError("queue id is required")
        self.store.save_queue(queue)
        self._wake_pump()
        return self.store.get_queue(queue["id"])
    if method == "delete_queue":
        self.store.delete_queue(params["id"])
        self._wake_pump()
        return {"deleted": params["id"]}
    if method in {"pause_queue", "resume_queue"}:
        queue = self.store.get_queue(params["id"])
        if not queue:
            raise KeyError("queue not found")
        queue["paused"] = method == "pause_queue"
        self.store.save_queue(queue)
        self._wake_pump()
        return queue
    if method == "pause_engine":
        self._engine_paused = True
        self.store.set_setting("engine_paused", True)
        self._wake_pump()
        return {"paused": True}
    if method == "resume_engine":
        self._engine_paused = False
        self.store.set_setting("engine_paused", False)
        self._wake_pump()
        return {"paused": False}
    if method in {"tasks_pause_all", "tasks_resume_all", "tasks_stop_all"}:
        return self._bulk_transfer_action(method, params)
    if method == "retry_decision":
        policy = RetryPolicy(**{key: value for key, value in (params.get("policy") or {}).items() if key in RetryPolicy.__dataclass_fields__})
        return decide_retry(params.get("error", ""), int(params.get("attempt", 0)), policy,
                            params.get("status_code"), params.get("retry_after")).to_dict()
    if method == "classify_failure":
        return {"failure": classify_failure(params.get("error", ""), params.get("status_code")).value}
    if method == "verify_download":
        task = self.store.get(params["task_id"]) if params.get("task_id") else None
        known = (task.integrity if task else None) or {}
        expected_size = params.get("expected_size")
        # Someone asked for the sum, so it is worked out even when there is none to compare it with.
        report = verify_file(params["path"], expected_size=known.get("expected_size") if expected_size is None else expected_size,
                             expected_checksum=params.get("expected_checksum"), algorithm=params.get("algorithm", "sha256"),
                             content_type=params.get("content_type"), etag=params.get("etag"),
                             last_modified=params.get("last_modified"), always_hash=True)
        # A match with the provider's own checksum says more than a sum without one.
        if task and (known.get("state") != "verified" or report.state in {"verified", "corrupt"}):
            task.integrity = report.to_dict()
            self.store.save(task)
        return report.to_dict()
    if method == "clear_completed_tasks":
        completed_tasks = (
            self.store.list_by_state("completed")
            if isinstance(self.store, TaskStore)
            else [task for task in self.store.list() if task.state == "completed"]
        )
        completed = [task.id for task in completed_tasks]
        for task_id in completed:
            self.store.delete(task_id)
        if hasattr(self, "_prune_multipart_probe_state"):
            for task in completed_tasks:
                is_mp, pkey, _ = self._task_multipart_info(task)
                if is_mp and pkey:
                    self._prune_multipart_probe_state(pkey)
        return {"deleted": len(completed), "affected_ids": completed}
    if method == "add_task":
        if duplicates.INSIDE not in params:
            return duplicates.add(self, params)
        input_url = _normalize_input_url(params.get("url"))
        destination = effective_directory(params.get("destination") or self.store.get_setting(
            "download_directory", str(self.data_dir / "downloads")), self.data_dir, create=True)
        route_profile_id = params.get("route_profile_id") or self.store.get_setting("active_route_profile", "direct")
        known_profiles = {item.get("id") for item in self.routes.profiles() if isinstance(item, dict) and item.get("id")}
        known_profiles.add("direct")
        if route_profile_id not in known_profiles:
            raise ValueError("unknown route profile")
        browser_context = dict(params.get("browser_context") or {})
        for flag_key in ("auto_extract", "package_subfolder", "delete_archives_after_extract"):
            if flag_key in params and params[flag_key] is not None:
                browser_context[flag_key] = bool(params[flag_key])
        for meta_key in ("package_name", "package_kind", "collection_subtype", "mirror_host", "name_source", "release_name"):
            if params.get(meta_key):
                browser_context[meta_key] = str(params[meta_key]).strip()
        if params.get("add_anyway"):
            browser_context["add_anyway"] = True
        if browser_context.get("name_source") == "link" and params.get("display_name") and not is_file_link(input_url) \
                and (self.plugins.detect_provider(input_url) or "generic") == "generic":
            # Buttons of one page can share its address: their texts tell them apart.
            browser_context["link_label"] = str(params["display_name"])
        if isinstance(params.get("media_options"), dict):
            from ..media_tools import normalize_media_options
            browser_context["media_options"] = normalize_media_options(
                params["media_options"], self._ui_settings().get("media")
            )
        from ..archive_passwords import store_hint_refs
        from ..password_hints import normalize_source_origin
        origin = (
            normalize_source_origin(browser_context.get("page_origin"))
            or normalize_source_origin(browser_context.get("page_url"))
            or normalize_source_origin(params.get("referrer"))
        )
        if origin:
            browser_context["source_origin"] = origin
        merged_hint_refs: list[str] = []
        for raw_ref in (params.get("password_hint_refs") or browser_context.get("password_hint_refs") or []):
            if isinstance(raw_ref, str) and raw_ref.startswith(("keychain://", "secret://")):
                validated_ref = self.secrets.validate(raw_ref)
                if validated_ref not in merged_hint_refs:
                    merged_hint_refs.append(validated_ref)
        if isinstance(params.get("password_hints"), list) and params["password_hints"]:
            for ref in store_hint_refs(self.secrets, params["password_hints"]):
                if ref not in merged_hint_refs:
                    merged_hint_refs.append(ref)
        if merged_hint_refs:
            browser_context["password_hint_refs"] = merged_hint_refs[:20]
        _SENSITIVE_REQ_HEADERS = {"authorization", "proxy-authorization", "cookie", "set-cookie", "x-api-key"}
        raw_req_headers = {str(key): str(value) for key, value in (params.get("request_headers", {}) or {}).items()}
        persisted_req_headers = {k: v for k, v in raw_req_headers.items() if k.lower() not in _SENSITIVE_REQ_HEADERS}
        ephemeral_req_headers = {k: v for k, v in raw_req_headers.items() if k.lower() in _SENSITIVE_REQ_HEADERS and v}
        task = DownloadTask(input_url, destination, params.get("display_name"), params.get("password_ref"),
                            route_profile_id=route_profile_id,
                            alternate_urls=params.get("alternate_urls", params.get("alternatives", [])),
                            priority=int(params.get("priority", 0)), queue_id=params.get("queue_id", "default"),
                            queue_order=int(params.get("queue_order", 0)), scheduled_at=params.get("scheduled_at"),
                            category=params.get("category"),
                            duplicate_strategy=params.get("duplicate_strategy") or ("rename" if params.get("add_anyway") else "skip"),
                            source_fingerprint=hashlib.sha256(input_url.encode("utf-8")).hexdigest(),
                            request_headers=persisted_req_headers, referrer=params.get("referrer"),
                            browser_context=browser_context,
                            selected_item_ids=list(params["selected_item_ids"]) if "selected_item_ids" in params and params["selected_item_ids"] is not None else None,
                            account_ref=params.get("account_ref") or browser_context.get("account_ref"))
        if ephemeral_req_headers:
            store_eph = getattr(self, "_ephemeral_task_headers", None)
            if store_eph is None:
                store_eph = {}
                self._ephemeral_task_headers = store_eph
            store_eph[task.id] = ephemeral_req_headers
        if params.get("package_key"):
            raw_pkey = str(params["package_key"]).strip()
            if raw_pkey and not (os.path.isabs(raw_pkey) or ":\\" in raw_pkey):
                task.package_key = raw_pkey
        if params.get("package_part_number") is not None:
            try:
                task.package_part_number = int(params["package_part_number"])
            except (ValueError, TypeError):
                pass
        if params.get("package_part_count") is not None:
            try:
                task.package_part_count = int(params["package_part_count"])
            except (ValueError, TypeError):
                pass
        if (known := duplicates.existing(self, task, params)) is not None:
            return known
        # Score the display_name; include explicit display_name as provider candidate so web script endpoints never clobber it.
        _url_cands = _title_scorer.extract_url_candidates(input_url)
        _intake_cands = list(_url_cands)
        if task.display_name and "://" not in task.display_name:
            _intake_cands.insert(0, _title_scorer.TitleCandidate(task.display_name, "provider"))
        _scored_name = _title_scorer.best_title(_intake_cands, task.display_name or "")
        if _scored_name and _scored_name != task.display_name:
            task.display_name = _scored_name
        _release = str(browser_context.get("release_name") or "")
        if _release and (not task.display_name or (browser_context.get("name_source") == "link" and _title_scorer.only_names_the_host(
                task.display_name, task.source_url, self.plugins.known_hosts()))):
            # "BuzzHeavier" says nothing about the file. The marker stays, so the host's real name still replaces this.
            task.display_name = _release
            browser_context["name_source"] = "link"
        if not self.store.get_queue(task.queue_id):
            raise ValueError("unknown queue")
        if task.duplicate_strategy not in {"skip", "overwrite", "rename", "prompt"}:
            raise ValueError("invalid duplicate strategy")
        if params.get("folder_path"):
            task.folder_path = str(params["folder_path"])
        if params.get("size") is not None:
            try:
                task.size = int(params["size"])
            except (ValueError, TypeError):
                telemetry_bus.record(
                    level="DEBUG",
                    subsystem="engine:intake",
                    message="[SIZE_IGNORED] Non-numeric size hint ignored during task intake",
                    context={"task_id": task.id, "size": str(params.get("size"))[:64]},
                )
        from ..collection_packages import (
            is_collection_package,
            make_collection_key,
            normalize_collection_subtype,
        )
        _tm_intake = (browser_context.get("media_options") or {}).get("trackMetadata") or {}
        is_collection = (
            is_collection_package(task)
            or browser_context.get("package_kind") == "collection"
            or (isinstance(_tm_intake, dict) and bool(_tm_intake.get("album")))
        )
        if is_collection:
            browser_context["package_kind"] = "collection"
            _col_title = str(browser_context.get("package_name") or _tm_intake.get("album") or "").strip()
            _col_artist = str(_tm_intake.get("album_artist") or _tm_intake.get("artist") or "").strip()
            _col_subtype = normalize_collection_subtype(
                browser_context.get("collection_subtype")
                or ("album" if isinstance(_tm_intake, dict) and _tm_intake.get("album") else None)
            )
            browser_context["collection_subtype"] = _col_subtype
            if _col_title and not browser_context.get("package_name"):
                browser_context["package_name"] = f"{_col_artist} — {_col_title}" if (_col_artist and _col_subtype == "album" and _col_artist.lower() not in _col_title.lower()) else _col_title
            if not task.package_key and _col_title:
                _col_origin = str(
                    browser_context.get("page_url")
                    or browser_context.get("source_origin")
                    or params.get("referrer")
                    or input_url
                )
                task.package_key = make_collection_key(
                    _col_title,
                    subtype=_col_subtype,
                    origin=_col_origin,
                    artist=_col_artist,
                )
            if task.package_part_number is None and _tm_intake.get("track_number") is not None:
                try:
                    task.package_part_number = int(_tm_intake["track_number"])
                except (ValueError, TypeError):
                    pass
            if task.package_part_count is None and _tm_intake.get("track_total") is not None:
                try:
                    task.package_part_count = int(_tm_intake["track_total"])
                except (ValueError, TypeError):
                    pass
            if self._package_subfolder_enabled([task]) and _col_title and not params.get("folder_path") and not params.get("subfolder_applied"):
                _safe_title = self._package_folder_name(_col_title)
                _safe_artist = self._package_folder_name(_col_artist) if (_col_artist and _col_subtype == "album") else ""
                _rel_col = Path(_safe_artist, _safe_title) if _safe_artist else Path(_safe_title)
                _dest_path = Path(task.destination)
                if not self._already_in_package_folder(_dest_path, _col_title):
                    _col_dir = (_dest_path / _rel_col).resolve()
                    if _col_dir.exists() and not _col_dir.is_dir():
                        _col_dir = free_path(_col_dir)
                    _col_dir.mkdir(parents=True, exist_ok=True)
                    task.destination = str(_col_dir)
                    task.folder_path = str(_col_dir)
            is_mp, pkey, pnum, part1 = False, task.package_key or "", task.package_part_number or 1, None
        else:
            is_mp, pkey, pnum, part1 = self._multipart_intake_identity(task)
        critical_trace.mark(
            "multipart.intake",
            event="state",
            identity=critical_trace.TraceIdentity(
                package_id=(pkey or task.package_key) or None, task_id=task.id,
                part_number=pnum if is_mp else None,
                attempt_id=task.retry_count + 1,
            ),
            multipart=is_mp,
            leader_task_id=part1.id if part1 else None,
            initial_state=task.state,
        )
        if is_mp and pkey:
            if self._package_subfolder_enabled([task]) and not params.get("subfolder_applied"):
                if part1 and part1.destination and Path(part1.destination).is_absolute():
                    task.destination = part1.destination
                else:
                    base_name = str(browser_context.get("package_name") or "").strip() or self._package_key_base(pkey)
                    dest_path = Path(task.destination)
                    if base_name and not self._already_in_package_folder(dest_path, base_name):
                        folder_name = self._package_folder_name(base_name)
                        nested = (dest_path / folder_name).resolve()
                        if nested.exists() and not nested.is_dir():
                            nested = free_path(nested)
                        nested.mkdir(parents=True, exist_ok=True)
                        task.destination = str(nested)
                        task.folder_path = str(nested)
            part1_pnum = (part1.package_part_number or self._task_multipart_info(part1)[2]) if part1 else 1
            if pnum > 1 and (part1 is None or part1_pnum >= pnum):
                # Out-of-order intake: a non-leader never dispatches before Part 1.
                if part1 is not None:
                    task.package_leader_id = part1.id
                task.state = "pending_probe"
                task.error = "Waiting for Part 1 to resolve"
                if part1 and part1.size and task.size is None:
                    task.size = part1.size
            elif part1 is not None and part1_pnum < pnum:
                task.package_leader_id = part1.id
                if not self._part1_proven(part1):
                    task.state = "pending_probe"
                    task.error = f"Waiting for Part {part1_pnum} to resolve"
                if part1.size and task.size is None:
                    task.size = part1.size
            if pnum == 1:
                self._hold_package_siblings_for_leader(task, pkey)
                if task.size:
                    self._propagate_multipart_size(task)
        if (known := duplicates.insert(self, task, params)) is not None:
            return known
        capture_batch_id = str(params.get("capture_batch_id") or "").strip()
        if capture_batch_id:
            red_input = redacted_url(strip_tracking_params(input_url))
            for (b_id, _cand_id), live_url in self._live_capture_urls.items():
                if b_id == capture_batch_id and redacted_url(strip_tracking_params(live_url)) == red_input:
                    self._remember_live_url(self._live_task_urls, task.id, live_url, 512)
                    break
            batch = self.store.get_capture_batch(batch_id=capture_batch_id)
            if batch:
                imported = list(batch.get("imported_task_ids") or []) + [task.id]
                self.store.update_capture_batch(capture_batch_id, state="imported", imported_task_ids=imported)
        self.events.emit("TaskCreated", task.id, task.to_dict(), f"created:{task.id}")
        self._wake_pump()
        return {**task.to_dict(), **duplicates.same_file(self, task)}
    if method == "duplicate_tasks":
        return {"ids": duplicates.copies(self)}
    if method == "remove_duplicate_tasks":
        return duplicates.remove_copies(self, list(params.get("ids") or []))
    if method == "use_as_other_host":
        return duplicates.use_as_other_host(self, str(params["id"]), str(params["into"]))
    if method == "download_task":
        existing = self.store.get(params["id"])
        if existing and rust_handover.belongs_to_rust(self, existing, params):
            telemetry_bus.record(
                level="WARN",
                subsystem="engine:coexistence",
                message=f"[PYTHON_START_GUARD_BLOCKED] Refusing Python download_task for Rust-owned task {existing.id}",
                context={
                    "method": method,
                    "task_id": existing.id,
                    "lease_id": existing.lease_id,
                    "state": existing.state,
                    "scheduler_owner": getattr(self, "_scheduler_owner", "python"),
                },
            )
            return existing.to_dict()
        if existing and (existing.state in _RUNNING_TASK_STATES or existing.state in _TERMINAL_TASK_STATES):
            return existing.to_dict()
        task = self._check_task_revision(params["id"], params.get("expected_revision", params.get("revision")))
        if task.state in _RUNNING_TASK_STATES or task.state in _TERMINAL_TASK_STATES:
            # The scheduler started it between the two reads.
            return task.to_dict()
        normalized_url = _normalize_input_url(task.source_url)
        if normalized_url != task.source_url:
            task.source_url = normalized_url
            task.source_fingerprint = hashlib.sha256(normalized_url.encode("utf-8")).hexdigest()
            self.store.save(task)
        is_mp, pkey, pnum, part1 = self._multipart_intake_identity(task)
        # Rust admitted what it hands over: its queue, schedule and part order were checked there.
        admitted = rust_handover.rust_schedules(self)
        if is_mp and pkey and not admitted:
            # A solved per-file challenge owns an engine-private provider
            # continuation. Reapplying the sentinel gate here would discard
            # that progress and strand the sibling in pending_probe while
            # part 1 waits for it at the transfer-admission barrier.
            has_provider_continuation = task.id in getattr(self, "_provider_continuations", {})
            part1_pnum = (part1.package_part_number or self._task_multipart_info(part1)[2]) if part1 else 1
            if pnum > 1 and part1 is not None and part1_pnum < pnum and part1.state in multipart_gate.ABANDONED_STATES:
                # Part 1 cannot lead: wait for the lowest part that can, if it
                # comes before this one.
                part1 = self._usable_package_leader(task, pkey, pnum)
                part1_pnum = self._task_multipart_info(part1)[2] if part1 else pnum
            if part1 is not None and part1_pnum < pnum:
                task.package_leader_id = part1.id
                # Match multipart_gate.sibling_decision: once any sibling in the
                # package is already streaming/completed, the package stays unlocked
                # even if part 1 later failed or retried. Without this check,
                # _schedule_multipart_probes releases the sibling to queued and
                # start_task immediately parks it back into pending_probe every 0.5s.
                package_streaming = any(
                    member.state in multipart_gate.STREAMING_STATES
                    for member in self._package_members(
                        pkey, (urlsplit(task.source_url).hostname or "").lower()
                    )
                )
                if not self._part1_proven(part1) and not package_streaming and not has_provider_continuation:
                    self._transition(task, "pending_probe", "TaskStateChanged",
                                     f"Waiting for Part {part1_pnum} to resolve")
                    self.store.save(task)
                    return task.to_dict()
                if has_provider_continuation and not self._part1_proven(part1):
                    self._log_task(
                        task, "debug", "multipart_admission",
                        "Resuming file-owned provider continuation past the sentinel gate",
                        {"package_key": pkey, "leader_id": part1.id,
                         "reason": "provider_continuation_ready"},
                    )
                if part1.size and task.size is None:
                    task.size = part1.size
                if task.state == "pending_probe":
                    task.state = "queued"
                    task.error = None
                self.store.save(task)
            elif task.state == "pending_probe":
                # No earlier part can lead. Parts still being added wait a
                # moment, so adding 4,2,1,3 does not start part 4 first.
                settled_at = getattr(self, "_multipart_settled", {}).get(pkey, (None, time.time()))[1]
                if time.time() - settled_at < multipart_gate.LEADER_SETTLE_SECONDS:
                    return task.to_dict()
                task.state, task.error = "queued", None
                self.store.save(task)
        self._assert_task_can_activate(task)
        if task.backend == "rust-direct":
            task.backend = "rust"  # From here on this engine runs it, not the desktop shell.
        if params.get("_rust_handed_off") and not task.route_profile_id:
            # Rust chose the route from the settings; going on without it would be direct.
            task.route_profile_id = params.get("route_profile_id")
        queue = self.store.get_queue(task.queue_id or "default")
        if not admitted and queue and (queue.get("paused") or not queue.get("enabled")):
            task.state, task.paused_reason = "queued", "Queue is paused or disabled"
            self.store.save(task)
        if self._engine_paused and not admitted:
            task.state, task.paused_reason = "queued", "Engine is paused"
            self.store.save(task)
            return task.to_dict()
        if not admitted and task.scheduled_at is not None and float(task.scheduled_at) > time.time():
            task.state, task.paused_reason = "queued", "Waiting for scheduled start"
            self.store.save(task)
            return task.to_dict()
        if task.id not in self._futures or self._futures[task.id].done():
            control = _TaskControl()
            if params.get("_rust_handed_off"):
                rust_handover.take(self, task.id)
            self._controls[task.id] = control
            task.state, task.error = "queued", None
            # An answer on its way to the site keeps its marker: the resumed
            # attempt's outcome is the site's verdict on it.
            carried = task.user_challenge if isinstance(task.user_challenge, dict) and task.user_challenge.get("verifying") else {}
            task.paused_reason, task.user_action = None, None
            task.user_challenge = {k: carried[k] for k in ("challenge_id", "verifying", "generation") if k in carried}
            self.store.save_with_event(task, "TaskQueued", task.to_dict(), f"queued:{task.id}:{task.retry_count}")
            backend = params.get("backend")
            if backend is not None:
                backend = str(backend).strip().lower()
                if backend not in {"custom", "rust"}:
                    raise ValueError("backend must be custom or rust")
            group = (urlsplit(task.source_url).hostname or "unknown").lower()
            future = asyncio.run_coroutine_threadsafe(
                self._enqueue_task(task.id, params.get("secrets", {}), control, backend, group),
                self._loop,
            )
            self._futures[task.id] = future
        return task.to_dict()
    if method == "pause_task":
        tid = params["id"]
        control = self._controls.get(tid)
        if control is None:
            control = _TaskControl()
            self._controls[tid] = control
        reason = control.pause_for(str(params.get("reason") or task_stops.PAUSED_BY_USER))
        task_stops.stop_solving(self, tid, reason)
        self._stall_watchdog_state.pop(tid, None)
        self._queue_waits.pop(tid, None)
        if self._live_progress.pop(tid, None) is not None:
            self._live_progress_rev += 1
        result = self._set_state(tid, "paused", params.get("expected_revision", params.get("revision")),
                                 paused_reason=reason)
        self.events.emit("TaskPaused", tid, result)
        self._wake_pump()
        return result
    if method == "resume_task":
        existing = self.store.get(params["id"])
        if existing and rust_handover.belongs_to_rust(self, existing, params):
            telemetry_bus.record(
                level="WARN",
                subsystem="engine:coexistence",
                message=f"[PYTHON_START_GUARD_BLOCKED] Refusing Python resume_task for Rust-owned task {existing.id}",
                context={
                    "method": method,
                    "task_id": existing.id,
                    "lease_id": existing.lease_id,
                    "state": existing.state,
                    "scheduler_owner": getattr(self, "_scheduler_owner", "python"),
                },
            )
            return existing.to_dict()
        task = self._check_task_revision(params["id"], params.get("expected_revision", params.get("revision")))
        if task.state in {"canceled", "failed"}:
            return self.dispatch("retry_task", params)
        self._assert_task_can_activate(task)
        control = self._controls.get(params["id"])
        if control:
            control.pause.clear()
        if self._loop and self._loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(self.resources.reset_circuits(), self._loop).result(timeout=2)
            except Exception:
                pass
        self.events.emit("TaskResumed", params["id"], task.to_dict())
        self._wake_pump()
        # The revision was checked above. The queue may have started or updated the task since then.
        return self.dispatch("download_task", {"id": params["id"], "secrets": params.get("secrets", {})})
    if method == "set_task_options":
        task = self.store.get(params["id"])
        if not task:
            raise KeyError("task not found")
        allowed = {key: params[key] for key in ("priority", "queue_id", "queue_order", "scheduled_at", "category", "duplicate_strategy") if key in params}
        if "priority" in allowed and allowed["priority"] is not None:
            try:
                allowed["priority"] = int(allowed["priority"])
            except (ValueError, TypeError):
                raise ValueError("priority must be an integer")
        if "queue_order" in allowed and allowed["queue_order"] is not None:
            try:
                allowed["queue_order"] = int(allowed["queue_order"])
            except (ValueError, TypeError):
                raise ValueError("queue_order must be an integer")
        if "scheduled_at" in allowed and allowed["scheduled_at"] is not None:
            try:
                allowed["scheduled_at"] = float(allowed["scheduled_at"])
            except (ValueError, TypeError):
                raise ValueError("scheduled_at must be a timestamp number")
        if "queue_id" in allowed and not self.store.get_queue(allowed["queue_id"]):
            raise ValueError("unknown queue")
        if "duplicate_strategy" in allowed and allowed["duplicate_strategy"] not in {"skip", "overwrite", "rename", "prompt"}:
            raise ValueError("invalid duplicate strategy")
        # Handle display_name separately â€” optionally rename file on disk for completed tasks
        if "display_name" in params:
            new_name = str(params["display_name"]).strip()
            if not new_name:
                raise ValueError("display_name cannot be empty")
            self._check_task_revision(task.id, params.get("expected_revision", params.get("revision")))
            old_dest = getattr(task, "destination", None) or getattr(task, "folder_path", None)
            if old_dest and task.state == "completed":
                old_path = Path(old_dest)
                if old_path.exists() and old_path.is_file():
                    new_path = old_path.with_name(new_name)
                    if new_path.name != new_name or new_name in {".", ".."}:
                        raise ValueError("a file name cannot contain a folder")
                    if os.path.lexists(new_path) and path_key(new_path) != path_key(old_path):
                        raise ValueError(f"a file named {new_name} already exists in this folder")
                    try:
                        old_path.rename(new_path)
                        task.destination = str(new_path)
                        self._record_task_file(task, new_path, created=True)
                    except OSError as exc:
                        raise ValueError(f"could not rename file on disk: {exc}") from exc
            task.display_name = new_name
            task.browser_context = {k: v for k, v in (task.browser_context or {}).items() if k != "name_source"}
        for key, value in allowed.items():
            setattr(task, key, value)
        expected_revision = params.get("expected_revision", params.get("revision"))
        if expected_revision is None:
            self.store.save(task)
        else:
            self.store.save_if_revision(task, int(expected_revision))
        self._wake_pump()
        return task.to_dict()
    if method in {"retry_task", "retry_failed"}:
        if self._loop and self._loop.is_running():
            try:
                asyncio.run_coroutine_threadsafe(self.resources.reset_circuits(), self._loop).result(timeout=2)
            except Exception as err:
                telemetry_bus.record(
                    level="WARN",
                    subsystem="engine:concurrency",
                    message="[CIRCUIT_RESET_FAILED] Could not reset transfer circuits before retry",
                    context={"error": str(err)[:200]},
                )
        ids = [params["id"]] if method == "retry_task" else [task.id for task in self.store.list() if task.state == "failed"]
        result = []
        for task_id in ids:
            existing = self.store.get(task_id)
            if existing and rust_handover.belongs_to_rust(self, existing, params):
                telemetry_bus.record(
                    level="WARN",
                    subsystem="engine:coexistence",
                    message=f"[PYTHON_START_GUARD_BLOCKED] Refusing Python {method} for Rust-owned task {existing.id}",
                    context={
                        "method": method,
                        "task_id": existing.id,
                        "lease_id": existing.lease_id,
                        "state": existing.state,
                        "scheduler_owner": getattr(self, "_scheduler_owner", "python"),
                    },
                )
                result.append(existing.to_dict())
                continue
            task = self._check_task_revision(task_id, params.get("expected_revision") if method == "retry_task" else None)
            # An explicit user retry overrides a stale host-pressure freeze,
            # resets the retry budget, and drops stale cached direct URLs or
            # dead provider continuations so the task gets a genuinely fresh run.
            retry_hosts = {(urlsplit(task.source_url or "").hostname or "").lower()}
            for item in task.resolved or ():
                dh = (urlsplit(item.direct_url or "").hostname or "").lower()
                if dh:
                    retry_hosts.add(dh)
            for retry_host in retry_hosts:
                if retry_host:
                    host_control.reset(retry_host, reason="manual_retry")
            ctrl = self._controls.get(task.id)
            if ctrl:
                ctrl.pause.clear()
                ctrl.cancel.clear()
            self._live_task_urls.pop(task.id, None)
            self._provider_continuations.pop(task.id, None)
            task.retry_count = 0
            page_visit.reset(task)
            if _waits_for_free_limit(task):
                task.scheduled_at = None
            task.state, task.error, task.paused_reason = "queued", None, None
            expected_revision = params.get("expected_revision") if method == "retry_task" else None
            if expected_revision is None:
                self.store.save(task)
            else:
                self.store.save_if_revision(task, int(expected_revision))
            retry_params = {"id": task.id, "secrets": params.get("secrets", {})}
            if params.get("backend") is not None:
                retry_params["backend"] = params["backend"]
            result.append(self.dispatch("download_task", retry_params))
        return result[0] if method == "retry_task" and result else result
    if method == "switch_task_host":
        return other_hosts.switch(self, str(params["id"]), str(params["host"]))
    if method == "hosts_refusing":
        return other_hosts.refusing(self, list(params.get("hosts") or [])[:200])
    if method == "cancel_task":
        control = self._controls.get(params["id"])
        if control:
            control.cancel.set()
        task_stops.stop_solving(self, params["id"], "download canceled")
        self._stall_watchdog_state.pop(params["id"], None)
        self._provider_continuations.pop(params["id"], None)
        self._live_task_urls.pop(params["id"], None)
        result = self._set_state(params["id"], "canceled", params.get("expected_revision", params.get("revision")))
        self.events.emit("TaskCanceled", params["id"], result)
        self._wake_pump()
        return result
    if method == "delete_task":
        delete_files = bool(params.get("delete_files", False) or params.get("delete_from_disk", False))
        # The same default as the Rust side, which hands a batch with an active download over to here.
        recycle = delete_files and recycle_bin.AVAILABLE and bool(params.get("recycle", True))
        not_recycled: list[Path] = []
        raw_ids = params.get("ids")
        if raw_ids and isinstance(raw_ids, list):
            target_ids = [str(x) for x in raw_ids]
        elif "id" in params and params["id"]:
            target_ids = [str(params["id"])]
        else:
            return {"affected_ids": [], "skipped": [{"id": "", "reason": "no task id specified"}]}

        deleted_ids = []
        skipped = []
        affected_all = []
        last_rev = None

        for tid in target_ids:
            self._deleted_task_ids.add(tid)
            task = self.store.get(tid)
            if not task:
                skipped.append({"id": tid, "reason": "task not found"})
                continue
            control = self._controls.get(tid)
            if control:
                control.cancel.set()
            task_stops.stop_solving(self, tid, "download deleted")
            for job in self.store.list_archive_jobs(task_id=tid):
                job_state = job.get("state") if isinstance(job, dict) else getattr(job, "state", None)
                job_id = job.get("id") if isinstance(job, dict) else getattr(job, "id", None)
                if job_id and job_state in {"queued", "running", "needs_user"}:
                    try:
                        self.dispatch("cancel_archive_job", {"job_id": job_id})
                    except Exception:
                        pass
            self._stall_watchdog_state.pop(tid, None)
            self._controls.pop(tid, None)
            self._telemetry_samples.pop(tid, None)
            self._telemetry_session.pop(tid, None)
            if self._live_progress.pop(tid, None) is not None:
                self._live_progress_rev += 1
            self._last_progress_save.pop(tid, None)
            self._live_task_urls.pop(tid, None)
            self._provider_continuations.pop(tid, None)
            self._queue_waits.pop(tid, None)
            fut = self._futures.pop(tid, None)
            if fut and hasattr(fut, "cancel"):
                try:
                    fut.cancel()
                except Exception:
                    pass
            is_mp, deleted_pkey, _ = self._task_multipart_info(task)
            file_records = self.store.task_files(tid)
            self.store.delete(tid)
            if is_mp and deleted_pkey:
                self._prune_multipart_probe_state(deleted_pkey)
                if not any(self._task_multipart_info(other)[1] == deleted_pkey for other in self.store.list_multipart_tasks()):
                    self._package_autosolve_armed.discard(deleted_pkey)
                    self._package_solve_inflight.discard(deleted_pkey)
                    self._multipart_transfer_events.pop(deleted_pkey, None)
            should_clean_files = bool(delete_files) or (task.state != "completed" and not params.get("keep_partial_files"))
            if should_clean_files:
                not_recycled += self._delete_task_files(task, include_final=bool(delete_files), records=file_records, recycle=recycle)
                if fut is not None and not fut.done():
                    pending = getattr(self, "_pending_file_cleanup", None)
                    if pending is None:
                        pending = {}
                        self._pending_file_cleanup = pending
                    pending[tid] = (task, bool(delete_files), file_records, recycle)
            self.events.emit("TaskDeleted", tid, {"id": tid})
            deleted_ids.append(tid)
            affected_all.append(tid)
            last_rev = task.revision

        self._wake_pump()
        answer = {
            "deleted": deleted_ids[0] if deleted_ids else None,
            "affected_ids": affected_all,
            "skipped": skipped,
            "revision": last_rev,
        }
        if delete_files:
            answer["recycled"] = recycle
        if not_recycled:
            answer["file_delete_error"] = f"{len(not_recycled)} file(s) could not be moved to the Recycle Bin"
        return answer
    raise KeyError(f"unknown engine method: {method}")

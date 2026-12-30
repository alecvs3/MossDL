"""RPC handlers for the archives_media domain (extracted from EngineService._dispatch_internal)."""
from __future__ import annotations

from typing import Any
from .. import archive_preview
from .. import inner_archives
from .. import integrity_check
from .. import multipart_check
from .. import remote_extract
from .. import route_http
from ..archive_joiner import MultiPartDetector
from ..media_pipeline import parse_media
from ..models import ArchiveJob
from ..models import MediaPlan
from ..models import MediaSegment
from ..paths import effective_directory
from ..paths import validate_directory
from ..service_common import _TaskControl
from ..service_common import _normalize_input_url
from ..telemetry import spawn_thread_with_context
from ..url_cleanup import strip_tracking_params
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4
import asyncio
import contextlib
import hashlib
import urllib.error

METHODS: tuple[str, ...] = (
    "media_capabilities",
    "media_update_ytdlp",
    "media_components",
    "media_preview",
    "media_inspect",
    "media_inspect_start",
    "media_inspect_poll",
    "media_extract",
    "media_metadata",
    "helper_invoke",
    "helper_status",
    "helper_cancel",
    "media_plan",
    "media_assemble",
    "list_hashes",
    "list_archive_jobs",
    "archive_extract_job",
    "archive_enqueue_extract",
    "archive_preview",
    "archive_inner_list",
    "archive_inner_extract",
    "archive_check_multipart",
    "archive_verify_sidecar",
    "archive_extract_remote_zip",
    "retry_archive_job",
    "archive_password_suggestions",
    "list_site_password_origins",
    "forget_site_password",
    "cancel_archive_job",
    "archive_detect_package",
    "archive_join_parts",
    "archive_pipeline",
    "archive_probe",
    "archive_list",
    "archive_test",
    "archive_extract",
    "extract_task",
    "native_download_completed",
)


def handle(self: Any, method: str, params: dict[str, Any]) -> Any:
    if method == "media_capabilities":
        from ..media_tools import media_capabilities
        custom_ff = str(params.get("ffmpeg_path") or self._ui_settings().get("media", {}).get("mediaFfmpegPath") or "")
        return media_capabilities(custom_ff)
    if method == "media_update_ytdlp":
        return self.media_components.update_legacy()
    if method == "media_components":
        return self.media_components.request(params)
    if method == "media_preview":
        from ..media_preview import fetch_media_preview
        target_url = str(params.get("url") or "").strip()
        if not target_url:
            raise ValueError("url is required")
        return fetch_media_preview(target_url) or {}
    if method == "media_inspect":
        from ..media_extractor import MediaExtractor
        from ..media_tools import normalize_media_options
        target_url = str(params.get("url") or "").strip()
        if not target_url:
            raise ValueError("url is required")
        opts = normalize_media_options(params.get("media_options"), self._ui_settings().get("media"))
        host = (urlsplit(target_url).hostname or "").lower()
        sess = self.get_host_session(host) if host else {}
        login_cookies, login_ua = self.get_browser_login_cookies(target_url)
        merged_cookies = {**(login_cookies or {}), **(sess.get("cookies") or {})} or None
        ua = sess.get("user_agent") or login_ua
        me = MediaExtractor()
        res = me.inspect_media(target_url, media_options=opts, cookies=merged_cookies, user_agent=ua)
        if not res:
            detail = str(me.last_error or "").strip()
            raise ValueError(f"Could not inspect media formats: {detail[:200]}" if detail else "Could not inspect media formats for this URL")
        return res
    if method == "media_inspect_start":
        from ..media_extractor import MediaExtractor
        from ..media_tools import normalize_media_options
        target_url = str(params.get("url") or "").strip()
        if not target_url:
            raise ValueError("url is required")
        opts = normalize_media_options(params.get("media_options"), self._ui_settings().get("media"))
        host = (urlsplit(target_url).hostname or "").lower()
        sess = self.get_host_session(host) if host else {}
        login_cookies, login_ua = self.get_browser_login_cookies(target_url)
        merged_cookies = {**(login_cookies or {}), **(sess.get("cookies") or {})} or None
        ua = sess.get("user_agent") or login_ua
        jobs = getattr(self, "_media_inspect_jobs", None)
        if jobs is None:
            jobs = self._media_inspect_jobs = {}
        if len(jobs) > 32:
            for old_key in list(jobs.keys())[:-16]:
                jobs.pop(old_key, None)
        job_id = str(uuid4())
        jobs[job_id] = {"status": "running", "result": None, "error": None}
        def _run_inspect(jid: str, u: str, o: dict[str, Any], c: dict[str, str] | None, agent: str | None) -> None:
            try:
                me = MediaExtractor()
                res = me.inspect_media(u, media_options=o, cookies=c, user_agent=agent)
                if res:
                    jobs[jid] = {"status": "done", "result": res, "error": None}
                else:
                    detail = str(me.last_error or "").strip()
                    msg = f"Could not inspect media formats: {detail[:200]}" if detail else "Could not inspect media formats for this URL"
                    jobs[jid] = {"status": "error", "result": None, "error": msg}
            except Exception as exc:
                jobs[jid] = {"status": "error", "result": None, "error": str(exc)}
        spawn_thread_with_context(_run_inspect, args=(job_id, target_url, opts, merged_cookies, ua), daemon=True, name="media-inspect")
        return {"job_id": job_id}
    if method == "media_inspect_poll":
        jid = str(params.get("job_id") or "")
        jobs = getattr(self, "_media_inspect_jobs", {})
        entry = jobs.get(jid)
        if not entry:
            return {"status": "error", "result": None, "error": "inspection job not found"}
        if entry["status"] != "running":
            jobs.pop(jid, None)
        return entry
    if method == "media_extract":
        url = _normalize_input_url(params["url"])
        result = self.universal_resolver.media_extractor.extract(url)
        if not result:
            raise ValueError("media extraction returned no stream")
        return {
            "source_url": result["source_url"],
            "title": result["title"],
            "duration": result["duration"],
            "thumbnail": result["thumbnail"],
            "selected_url": result["selected_url"],
            "formats": result.get("formats", []),
            "resolved_item": result["resolved_item"].to_dict(),
        }
    if method == "media_metadata":
        return self.plugins.media_metadata(strip_tracking_params(params["url"]))
    if method == "helper_invoke":
        return self._helper_invoke(params)
    if method == "helper_status":
        return self._helper_status(params)
    if method == "helper_cancel":
        return self._helper_cancel(params)
    if method == "media_plan":
        url = _normalize_input_url(params["url"])
        metadata = self.plugins.media_metadata(url)
        if metadata.get("variants") and not metadata.get("segments"):
            selected = metadata.get("selected_variant") or metadata["variants"][0]
            variant_url = selected.get("url")
            if variant_url:
                variants = metadata["variants"]
                import urllib.request
                with route_http.urlopen(urllib.request.Request(variant_url), timeout=20) as response:
                    body = response.read(8 * 1024 * 1024).decode("utf-8", errors="replace")
                # The list of qualities is on the first page only; without it nobody could choose another one.
                metadata = {**parse_media(variant_url, body).to_dict(), "variants": variants, "selected_variant": selected}
        return metadata
    if method == "media_assemble":
        raw = params.get("plan") or self.dispatch("media_plan", {"url": params["url"]})
        segments = [MediaSegment(**item) for item in raw.get("segments", [])]
        plan = MediaPlan(raw["kind"], raw["manifest_url"] if "manifest_url" in raw else raw["url"],
                         segments=segments, variants=raw.get("variants", []),
                         selected_variant=raw.get("selected_variant"), encrypted=bool(raw.get("encrypted")),
                         output_format=raw.get("output_format"), total_duration=raw.get("total_duration"))
        return self.media_assembler.assemble(plan, params["output"],
                                              ffmpeg=params.get("ffmpeg"),
                                              progress=lambda done, total: self.events.emit("MediaProgress", params.get("task_id"), {"done": done, "total": total}) if params.get("task_id") else None)
    if method == "native_download_completed":
        # The desktop shell downloaded an archive itself and leaves the unpacking to this engine.
        task = self.store.get(params["id"])
        if not task:
            raise KeyError("task not found")
        if task.state != "completed" or not (task.browser_context or {}).pop("unpack_pending", None):
            return {"queued": False}
        self.store.save(task)
        asyncio.run_coroutine_threadsafe(self._on_download_completed(task), self._loop).result(timeout=60)
        return {"queued": True}
    if method == "list_hashes":
        return self.store.list_hashes(params["task_id"])
    if method == "list_archive_jobs":
        return self.store.list_archive_jobs(params.get("task_id"))
    if method in {"archive_extract_job", "archive_enqueue_extract"}:
        path = Path(params["path"]).expanduser().resolve(strict=True)
        if not path.is_file():
            raise ValueError("archive input must be a file")
        task_id = params.get("task_id")
        task = self.store.get(task_id) if task_id else None
        if task_id and not task:
            raise KeyError("task not found")
        if task:
            task_root = Path(task.destination).resolve()
            if path != task_root and task_root not in path.parents:
                raise ValueError("archive input is outside the task destination")
        output_value = params.get("output_directory") or self.store.get_setting(
            "archive_directory", str(self.data_dir / "archives"))
        output = Path(effective_directory(str(output_value), self.data_dir, create=True))
        job_id = str(params.get("job_id") or uuid4())
        package_key = hashlib.sha256(f"extract|{task_id or ''}|{path}|{output}".encode("utf-8")).hexdigest()
        job = ArchiveJob(
            job_id, task_id or "", str(path), str(output), None, task.password_ref if task else params.get("password_ref"),
            params.get("policy") or self.resources.policy.to_dict(), "queued", package_key=package_key,
            operation="extract", expected_digest=params.get("expected_digest"),
        )
        persisted, created = self.store.insert_or_get_archive_job(job)
        if created:
            self._archive_event("ArchiveQueued", persisted)
        if persisted.state == "queued":
            self._schedule_archive_job(persisted.id)
        return persisted.to_dict()
    if method == "archive_preview":
        if params.get("task_ids"):
            return archive_preview.preview_tasks(self, list(params["task_ids"]))
        return archive_preview.preview_links(self, list(params["links"]))
    if method == "archive_inner_list":
        return inner_archives.preview(self, str(params["task_id"]))
    if method == "archive_inner_extract":
        return inner_archives.unpack(self, str(params["task_id"]), str(params["path"]))
    if method == "archive_check_multipart":
        return multipart_check.check_multipart_links(list(params.get("items") or []))
    if method == "archive_verify_sidecar":
        base_dir = params.get("base_dir")
        return integrity_check.verify_sidecar(str(params["sidecar_path"]), str(base_dir) if base_dir else None)
    if method == "archive_extract_remote_zip":
        # A download with its own route must not be fetched over another one. RPC threads are reused, so the route is put back.
        task = self.store.get(str(params["task_id"])) if params.get("task_id") else None
        route = route_http.task_route(self._usable_route_profile(task.route_profile_id)) if task else contextlib.nullcontext()
        with route:
            return remote_extract.extract_selected_remote_zip(
                str(params["url"]),
                str(params["target_dir"]),
                list(params.get("selected_paths") or []),
            )
    if method == "retry_archive_job":
        job_id = str(params["job_id"])
        job = self.store.get_archive_job(job_id)
        if not job:
            raise KeyError("archive job not found")
        if job.state not in {"failed", "canceled", "needs_user"}:
            raise ValueError(f"archive job in state {job.state} cannot be retried")
        expected_revision = params.get("expected_revision")
        password_ref = params.get("password_ref")
        if password_ref is not None:
            password_ref = self.secrets.validate(password_ref)
            if not self.secrets.resolve_operation(password_ref):
                raise ValueError("archive password reference is unavailable")
        output_directory = None
        if params.get("output_directory"):
            # "Extract to another folder": e.g. a drive with room for the output.
            validated = validate_directory(str(params["output_directory"]), self.data_dir, create=True)
            if not validated.get("valid"):
                raise ValueError(str(validated.get("error", "invalid archive output directory")))
            output_directory = str(Path(str(validated["path"])).resolve())
        queued = self.store.transition_archive_job(
            job_id, "queued", expected_revision=job.revision if expected_revision is None else expected_revision,
            password_ref=password_ref, output_directory=output_directory, recovery_reason="explicit_retry")
        if params.get("remember_for_origin"):
            self.__dict__.setdefault("_archive_remember_origin", {})[queued.id] = True
        self._archive_controls.pop(job_id, None)
        self._archive_event("ArchiveQueued", queued, reason="explicit_retry")
        self._schedule_archive_job(job_id)
        return queued.to_dict()
    if method == "archive_password_suggestions":
        from ..archive_passwords import get_job_suggestions
        job = self.store.get_archive_job(str(params["job_id"]))
        if not job:
            raise KeyError("archive job not found")
        return get_job_suggestions(self.store, self.secrets, job)
    if method == "list_site_password_origins":
        from ..archive_passwords import list_origins
        return list_origins(self.store, self.secrets)
    if method == "forget_site_password":
        from ..archive_passwords import forget_origin
        origin = str(params.get("origin") or "").strip()
        return {"forgotten": forget_origin(self.store, self.secrets, origin), "origin": origin}
    if method == "cancel_archive_job":
        job_id = str(params["job_id"])
        job = self.store.get_archive_job(job_id)
        if not job:
            raise KeyError("archive job not found")
        if job.state in {"completed", "failed", "canceled"}:
            return job.to_dict()
        control = self._archive_controls.setdefault(job_id, _TaskControl())
        control.cancel.set()
        if job.state == "queued":
            job = self.store.transition_archive_job(job_id, "canceled", expected_revision=params.get("expected_revision"))
            self._archive_event("ArchiveCanceled", job, reason="explicit_cancel")
        return self.store.get_archive_job(job_id).to_dict()
    if method == "archive_detect_package":
        return self.archive_orchestrator.inspect_file(params["path"])
    if method == "archive_join_parts":
        default_delete = bool(self._ui_settings()["general"].get("deleteArchivesAfterExtract", True))
        return self.archive_orchestrator.process_package(
            directory=params["directory"],
            base_name=params["base_name"],
            format_type=params.get("format_type", "split_binary"),
            output_directory=params.get("output_directory"),
            delete_parts_on_success=bool(params.get("delete_parts_on_success", default_delete)),
            password_ref=params.get("password_ref"),
        )
    if method == "archive_pipeline":
        default_delete = bool(self._ui_settings()["general"].get("deleteArchivesAfterExtract", True))
        path = Path(params["path"]).resolve()
        inspection = self.archive_orchestrator.inspect_file(path)
        if inspection.get("is_multipart"):
            if not inspection.get("complete"):
                return {"state": "waiting_for_parts", **inspection}
            return self.archive_orchestrator.process_package(
                path.parent, inspection["base_name"], inspection["format_type"],
                params.get("output_directory"), bool(params.get("delete_parts_on_success", default_delete)),
                params.get("password_ref"))
        if not path.is_file():
            raise FileNotFoundError(str(path))
        output = effective_directory(params.get("output_directory") or self.store.get_setting(
            "archive_directory", str(self.data_dir / "archives")), self.data_dir, create=True)
        result = self.archive_backend.extract(str(path), output, params.get("password_ref"),
                                              params.get("policy") or self.resources.policy.to_dict())
        return {"state": "completed", "input": str(path), "output_directory": output, **result}
    if method in {"archive_probe", "archive_list", "archive_test", "archive_extract"}:
        operation = method.removeprefix("archive_")
        if operation == "probe":
            return self.archive_backend.probe(params["path"], params.get("password_ref"), params.get("policy"))
        if operation == "list":
            return self.archive_backend.list(params["path"], params.get("password_ref"), params.get("policy"))
        if operation == "test":
            return self.archive_backend.test(params["path"], params.get("password_ref"), params.get("policy"))
        task_id = params.get("task_id")
        job_id = params.get("job_id", str(uuid4()))
        policy = params.get("policy") or self.resources.policy.to_dict()
        job = ArchiveJob(job_id, task_id or "", params["path"], params["output_directory"],
                         None, params.get("password_ref"), policy, "running")
        if task_id and self.store.get(task_id):
            self.store.save_archive_job(job)
            self.events.emit("ArchiveStarted", task_id, {"job_id": job_id, "path": params["path"]})
        try:
            result = self.archive_backend.extract(params["path"], params["output_directory"],
                                                   params.get("password_ref"), policy)
            job.state = "completed"
            if task_id and self.store.get(task_id):
                self.store.save_archive_job(job)
                self.events.emit("ArchiveCompleted", task_id, {"job_id": job_id, "result": result})
            return {"job_id": job_id, **result}
        except Exception as exc:
            job.state, job.error = "failed", str(exc)
            if task_id and self.store.get(task_id):
                self.store.save_archive_job(job)
                self.events.emit("ArchiveFailed", task_id, {"job_id": job_id, "error": str(exc)})
            raise
    if method == "extract_task":
        task = self.store.get(params["task_id"])
        if not task:
            raise KeyError("task not found")
        output_root = effective_directory(params.get("output_directory") or self.store.get_setting(
            "archive_directory", str(self.data_dir / "archives")), self.data_dir, create=True)
        task_output = Path(output_root) / task.id
        task_output.mkdir(parents=True, exist_ok=True)
        allowed = {Path(f"a{suffix}").suffix for suffix, _ in MultiPartDetector.SINGLE_ARCHIVE_SUFFIXES}
        jobs = []
        for item_index, item in enumerate(task.resolved):
            relative = item.relative_path or item.display_name
            archive_path = (Path(task.destination).resolve() / relative).resolve()
            destination_root = Path(task.destination).resolve()
            if archive_path != destination_root and destination_root not in archive_path.parents:
                raise ValueError("archive path escapes task destination")
            if archive_path.suffix.lower() not in allowed or not archive_path.is_file():
                continue
            job_id = str(uuid4())
            output_directory = task_output / str(item_index)
            output_directory.mkdir(parents=True, exist_ok=True)
            policy = params.get("policy") or self.resources.policy.to_dict()
            job = ArchiveJob(job_id, task.id, str(archive_path), str(output_directory),
                             archive_path.suffix.lower().lstrip("."), task.password_ref, policy, "running")
            self.store.save_archive_job(job)
            self.events.emit("ArchiveStarted", task.id, {"job_id": job_id, "path": str(archive_path)})
            try:
                result = self.archive_backend.extract(str(archive_path), str(output_directory),
                                                     task.password_ref, policy)
                job.state = "completed"
                self.store.save_archive_job(job)
                self.events.emit("ArchiveCompleted", task.id, {"job_id": job_id, "result": result})
                jobs.append({"job_id": job_id, "path": str(archive_path), "output_directory": str(output_directory), **result})
            except Exception as exc:
                job.state, job.error = "failed", str(exc)
                self.store.save_archive_job(job)
                self.events.emit("ArchiveFailed", task.id, {"job_id": job_id, "error": str(exc)})
                raise
        return {"task_id": task.id, "archives": jobs, "output_directory": str(task_output)}
    raise KeyError(f"unknown engine method: {method}")

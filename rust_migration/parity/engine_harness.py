"""Deterministic live EngineService + Event/Fault Injection harness.

Runs a genuine fresh-profile `EngineService` backed by a real SQLite v8 DB in a
temp directory, while giving tests deterministic hooks to:
  - Seed realistic single-file, failed, completed, and multi-part package tasks
  - Inject live events (`TaskProgress`, `TaskCompleted`, `TaskFailed`,
    `ArchiveChoiceRequired`, `CaptchaChallenge`, stale out-of-order revisions)
  - Inject faults (force specific RPC methods to fail or add latency)
  - Record an exact normalized RPC wire transcript for golden parity diffs
"""
from __future__ import annotations

import copy
import dataclasses
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from engine.models import DownloadTask
from engine.service import EngineService
from rust_migration.parity.protocol import RpcCallRecord


class EngineHarness:
    def __init__(self) -> None:
        self._tmpdir_obj = tempfile.TemporaryDirectory(prefix="mossdl_parity_")
        self.tmpdir = Path(self._tmpdir_obj.name)
        self.downloads_dir = self.tmpdir / "downloads"
        self.downloads_dir.mkdir(parents=True, exist_ok=True)
        self.service = EngineService(str(self.tmpdir))
        self._lock = threading.Lock()
        self._rpc_seq = 0
        self.rpc_log: list[RpcCallRecord] = []
        self.unexpected_rpc_errors: list[str] = []
        self._injected_faults: dict[str, dict[str, Any]] = {}
        self._synthetic_events: list[dict[str, Any]] = []
        self._synthetic_event_id = 100_000
        self._synthetic_captchas: list[dict[str, Any]] = []
        self._allow_rpc_errors_for: set[str] = set()
        self._expected_error_substrings: set[str] = set()
        self._last_opened_paths: list[str] = []
        self._window_actions: list[str] = []
        self._material: str = "none"

    def close(self) -> None:
        try:
            self.service.close()
        finally:
            self._tmpdir_obj.cleanup()

    def clear_rpc_log(self) -> None:
        with self._lock:
            self.rpc_log.clear()

    def inject_fault(self, method: str, error_msg: str, *, remaining: int = 1, delay_ms: int = 0) -> None:
        """Force the next `remaining` calls to `method` to raise a deterministic RPC error."""
        with self._lock:
            self._injected_faults[method] = {
                "error": error_msg,
                "remaining": remaining,
                "delay_ms": delay_ms,
            }
            self._allow_rpc_errors_for.add(method)
            self._expected_error_substrings.add(error_msg)
            self._expected_error_substrings.add(method)

    def clear_faults(self) -> None:
        with self._lock:
            self._injected_faults.clear()
            self._allow_rpc_errors_for.clear()

    def complete_onboarding(self) -> None:
        """Mark onboarding & tour complete in real SQLite so non-wizard scenarios start clean."""
        self.service.dispatch(
            "ui_settings_update",
            {
                "settings": {
                    "general": {
                        "onboardingCompleted": True,
                        "tutorialCompleted": True,
                        "lastSeenTourVersion": "99.0.0",
                    }
                }
            },
        )

    def seed_task(
        self,
        *,
        name: str,
        url: str,
        state: str = "queued",
        size: int = 10_485_760,
        completed_bytes: int = 0,
        provider: str = "direct",
        category: str = "archives",
        error: str | None = None,
        speed_bps: int = 0,
        revision: int = 1,
        package_key: str | None = None,
        package_part_number: int | None = None,
        package_part_count: int | None = None,
        package_leader_id: str | None = None,
        stage: str | None = None,
        stage_detail: dict[str, Any] | None = None,
    ) -> str:
        """Insert a deterministic task via TaskStore.save (bumps revisions cleanly)."""
        task_id = f"t-{uuid.uuid4().hex[:10]}"
        now = time.time()
        eta = (size - completed_bytes) / speed_bps if speed_bps > 0 and size > completed_bytes else None
        task = DownloadTask(
            id=task_id,
            source_url=url,
            destination=str(self.downloads_dir / name),
            display_name=name,
            provider=provider,
            state=state,  # type: ignore[arg-type]
            size=size,
            completed_bytes=completed_bytes,
            error=error,
            revision=revision,
            category=category,
            package_key=package_key,
            package_part_number=package_part_number,
            package_part_count=package_part_count,
            package_leader_id=package_leader_id,
            speed_bytes_per_second=float(speed_bps),
            average_speed_bytes_per_second=float(speed_bps),
            eta_seconds=eta,
            stage=stage or ("downloading" if state == "downloading" else state),
            stage_detail=dict(stage_detail or {}),
            stage_entered_at=now,
            started_at=now if state in {"downloading", "completed", "failed"} else None,
            finished_at=now if state in {"completed", "failed", "canceled"} else None,
        )
        self.service.store.save(task)
        return task_id

    def seed_multipart_package(self, base_name: str, parts: int = 3, state: str = "downloading") -> list[str]:
        """Seed a realistic multi-part `.partN.rar` package linked by `package_key`."""
        pkg_key = f"pkg:{base_name.lower()}"
        ids: list[str] = []
        leader_id: str | None = None
        for idx in range(1, parts + 1):
            part_name = f"{base_name}.part{idx}.rar"
            tid = self.seed_task(
                name=part_name,
                url=f"https://example.test/files/{part_name}",
                state=state,
                size=50_000_000,
                completed_bytes=25_000_000 if state == "downloading" else (50_000_000 if state == "completed" else 0),
                speed_bps=2_500_000 if state == "downloading" else 0,
                package_key=pkg_key,
                package_part_number=idx,
                package_part_count=parts,
                package_leader_id=leader_id,
            )
            if idx == 1:
                leader_id = tid
                t = self.service.store.get(tid)
                if t is not None:
                    t.package_leader_id = leader_id
                    self.service.store.save(t)
            ids.append(tid)
        return ids

    def update_task_db(self, task_id: str, **fields: Any) -> None:
        """Mutate a task via TaskStore.save so SQLite and tasks_revision stay synchronized."""
        task = self.service.store.get(task_id)
        if task is None:
            return
        for k, v in fields.items():
            if hasattr(task, k):
                setattr(task, k, v)
        if "revision" not in fields:
            task.revision = int(task.revision or 1) + 1
        self.service.store.save(task)

    def get_task_dict(self, task_id: str) -> dict[str, Any] | None:
        task = self.service.store.get(task_id)
        if task is None:
            return None
        return dataclasses.asdict(task)

    def inject_event(self, event_type: str, payload: dict[str, Any], *, task_id: str | None = None) -> int:
        """Queue a synthetic durable engine event returned by `list_events`."""
        with self._lock:
            self._synthetic_event_id += 1
            eid = self._synthetic_event_id
            self._synthetic_events.append(
                {
                    "id": eid,
                    "event_type": event_type,
                    "task_id": task_id or payload.get("task_id"),
                    "payload": copy.deepcopy(payload),
                    "created_at": time.time(),
                    "acknowledged": False,
                }
            )
            return eid

    def set_synthetic_captchas(self, challenges: list[dict[str, Any]]) -> None:
        with self._lock:
            self._synthetic_captchas = copy.deepcopy(challenges)

    def db_tasks(self) -> list[dict[str, Any]]:
        res = self.service.dispatch("list_tasks", {})
        if isinstance(res, list):
            return [dict(r) for r in res]
        if isinstance(res, dict) and isinstance(res.get("tasks"), list):
            return [dict(r) for r in res["tasks"]]
        return []

    def db_settings(self) -> dict[str, Any]:
        return self.service._ui_settings()

    def _normalize_params(self, params: dict[str, Any]) -> dict[str, Any]:
        """Strip ephemeral temp paths so golden RPC contracts are deterministic across runs."""
        tmp_str = str(self.tmpdir)

        def walk(v: Any) -> Any:
            if isinstance(v, str):
                return v.replace(tmp_str, "<TMPDIR>")
            if isinstance(v, dict):
                return {k: walk(val) for k, val in sorted(v.items()) if k not in {"action_key", "req_id"}}
            if isinstance(v, list):
                return [walk(x) for x in v]
            return v

        return walk(params)

    def handle_tauri_invoke(self, cmd: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Bridge Tauri `invoke(cmd, payload)` directly to the live EngineService."""
        args = payload or {}
        t0 = time.perf_counter()
        method = str(args.get("method") or cmd) if cmd == "engine_request" else cmd
        params = dict(args.get("params") or {}) if cmd == "engine_request" else dict(args)

        # Check injected faults first
        fault_err: str | None = None
        fault_delay = 0
        with self._lock:
            fault = self._injected_faults.get(method)
            if fault and fault["remaining"] > 0:
                fault["remaining"] -= 1
                fault_err = fault["error"]
                fault_delay = int(fault.get("delay_ms") or 0)
        if fault_delay > 0:
            time.sleep(fault_delay / 1000.0)
        if fault_err is not None:
            self._record_rpc(cmd, method, params, ok=False, error=fault_err, elapsed_ms=(time.perf_counter() - t0) * 1000)
            return {"ok": False, "error": fault_err}

        try:
            res = self._dispatch_inner(cmd, method, params)
            self._record_rpc(cmd, method, params, ok=True, elapsed_ms=(time.perf_counter() - t0) * 1000)
            return {"ok": True, "result": res}
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"
            self._record_rpc(cmd, method, params, ok=False, error=err_msg, elapsed_ms=(time.perf_counter() - t0) * 1000)
            with self._lock:
                if method not in self._allow_rpc_errors_for:
                    self.unexpected_rpc_errors.append(f"{cmd}({method}): {err_msg}")
            return {"ok": False, "error": str(exc)}

    def _dispatch_inner(self, cmd: str, method: str, params: dict[str, Any]) -> Any:
        if cmd == "engine_request":
            if method in {"tutorial_demo_start", "tutorial_demo_status", "tutorial_demo_stop"}:
                return {
                    "running": False,
                    "base_url": "",
                    "demo_dir": str(self.tmpdir),
                    "multipart_urls": [],
                    "explore_url": "",
                }
            if method == "log_event":
                return {"recorded": True, "seq_id": 1}
            if method == "logs_query":
                return {"events": [], "count": 0}
            if method == "intake_analyze":
                url = str(params.get("url") or "")
                leaf = url.rstrip("/").split("/")[-1] or "file.bin"
                return {
                    "url": url,
                    "kind": "file",
                    "provider": "direct",
                    "filename": leaf,
                    "size": 1048576,
                    "direct": True,
                    "supported": True,
                }
            if method == "add_task":
                # Deterministic add without triggering outbound internet I/O
                url = str(params.get("url") or "")
                name = str(params.get("display_name") or url.rstrip("/").split("/")[-1] or "download.bin")
                tid = self.seed_task(name=name, url=url, state="queued", size=1048576)
                return self.get_task_dict(tid)
            if method in {"pause_task", "resume_task", "cancel_task", "retry_task"}:
                tid = str(params.get("task_id") or params.get("id") or "")
                task = self.service.store.get(tid) if tid else None
                if task is not None:
                    target_state = {
                        "pause_task": "paused",
                        "resume_task": "downloading",
                        "cancel_task": "canceled",
                        "retry_task": "queued",
                    }[method]
                    self.update_task_db(tid, state=target_state, error=None if target_state != "failed" else task.error)
                    return self.get_task_dict(tid)
            if method == "list_events":
                res = self.service.dispatch(method, params)
                since_id = int(params.get("since_id") or 0)
                with self._lock:
                    extra = [e for e in self._synthetic_events if e["id"] > since_id]
                if isinstance(res, list):
                    return res + extra
                if isinstance(res, dict) and "events" in res:
                    res["events"] = list(res["events"]) + extra
                    return res
                return res
            if method == "ui_snapshot":
                res = self.service.dispatch(method, params)
                if isinstance(res, dict) and self._synthetic_captchas:
                    res["captcha_pending"] = copy.deepcopy(self._synthetic_captchas)
                return res
            return self.service.dispatch(method, params)

        if cmd == "check_python_environment":
            return {"installed": True, "version": "Python 3.12", "sidecar_available": True, "can_run": True}
        if cmd == "browser_status":
            return {"registered": True, "browsers": []}
        if cmd == "tray_available":
            return True
        if cmd == "set_window_material":
            self._material = str(params.get("material") or "none")
            return self._material
        if cmd == "window_action":
            self._window_actions.append(str(params.get("action") or ""))
            return None
        if cmd == "open_path":
            self._last_opened_paths.append(str(params.get("path") or ""))
            return None
        if cmd in {"pick_directory"}:
            return str(self.downloads_dir)
        if cmd in {
            "tray_set_labels", "dev_log", "set_window_theme_dark",
            "set_taskbar_progress", "set_keep_awake", "is_quiet_mode_active",
            "play_notification_sound", "reveal_in_folder", "reveal_files_in_folder",
        }:
            return False if cmd == "is_quiet_mode_active" else None
        return None

    def _record_rpc(
        self,
        cmd: str,
        method: str,
        params: dict[str, Any],
        *,
        ok: bool,
        error: str | None = None,
        elapsed_ms: float = 0.0,
    ) -> None:
        with self._lock:
            self._rpc_seq += 1
            self.rpc_log.append(
                RpcCallRecord(
                    seq=self._rpc_seq,
                    cmd=cmd,
                    method=method,
                    params=self._normalize_params(params),
                    ok=ok,
                    error=error,
                    elapsed_ms=round(elapsed_ms, 2),
                )
            )

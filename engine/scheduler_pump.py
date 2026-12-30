"""Queue windowing, task enqueueing, and scheduler pump loop extracted from EngineService."""
from __future__ import annotations

from . import rust_handover
from .errors import is_rust_lease
from .host_control import host_control
from .provider_widths import ServerSample
from .provider_widths import update_provider_widths
from .service_common import _TaskControl
from .service_common import _waits_for_free_limit
from .telemetry import telemetry_bus
from typing import Any
from urllib.parse import urlsplit
import asyncio
import time
from . import service as _svc


def queue_in_window(queue: dict[str, Any]) -> bool:
    start, end = queue.get("start_hour"), queue.get("end_hour")
    if start is None or end is None:
        return True
    hour = time.localtime().tm_hour
    return start <= hour < end if start <= end else hour >= start or hour < end

async def pump(self) -> None:
    last_watchdog_check = _svc.time.time()
    last_outbox_prune = _svc.time.time()
    while True:
        try:
            if self._pump_event is not None:
                self._pump_event.clear()
            now = _svc.time.time()
            if self._archive_reconcile_needed:
                self._archive_reconcile_needed = False
                try:
                    await self._reconcile_stranded_archives()
                except Exception as exc:
                    telemetry_bus.record(
                        level="WARNING",
                        subsystem="engine:archive",
                        message=f"[ARCHIVE_RECONCILE_FAILED] Stranded-archive sweep failed: {exc}",
                        context={"error": str(exc)[:300]},
                    )
            # Periodic event-outbox retention: acknowledged events older than
            # 24 h (or above the row cap) and orphaned rows are pruned so the
            # outbox cannot grow unbounded over long sessions.
            if now - last_outbox_prune >= 600.0:
                last_outbox_prune = now
                try:
                    self.store.prune_event_outbox()
                except Exception as exc:
                    telemetry_bus.record(
                        level="WARN",
                        subsystem="engine:db",
                        message=f"[OUTBOX_PRUNE_FAILED] {exc}",
                        context={"error": str(exc)},
                    )
            ui_general = self._ui_settings()["general"]
            auto_start = bool(ui_general.get("autoStart", True))
            rust_authoritative = (
                getattr(self, "_scheduler_owner", "python") == "rust"
                or str(ui_general.get("orchestratorMode", "legacy")) == "rust_authoritative"
            )
            rust_handover.share_pause(self)
            tasks = self.store.list_non_terminal()
            # Track per-origin backlog (queued + active files & bytes) for transfer-core's unified pool.
            origin_counts: dict[str, list[int]] = {}
            for t in tasks:
                if t.state in {"queued", "resolving", "preflight", "downloading", "retrying"}:
                    h = (urlsplit(t.source_url or "").hostname or "").lower()
                    if h:
                        entry = origin_counts.get(h)
                        rem = max(0, int(t.size or 0) - int(t.completed_bytes or 0))
                        if entry is None:
                            origin_counts[h] = [1, rem]
                        else:
                            entry[0] += 1
                            entry[1] += rem
            self._origin_queue_counts = {h: (v[0], v[1]) for h, v in origin_counts.items()}
            waits: dict[str, dict[str, Any]] = {}

            def hold(task_id: str, code: str, label: str, until: float | None = None) -> None:
                waits[task_id] = {"code": code, "label": label, **({"until": int(round(until))} if until else {})}

            if rust_authoritative:
                if not getattr(self, "_rust_pump_defer_logged", False):
                    self._rust_pump_defer_logged = True
                    telemetry_bus.record(
                        level="INFO",
                        subsystem="engine:coexistence",
                        message="[PYTHON_PUMP_DEFERRED_TO_RUST] Skipping Python queued-task dispatch while Rust owns scheduling",
                        context={"scheduler_owner": getattr(self, "_scheduler_owner", "python"),
                                 "orchestrator_mode": str(ui_general.get("orchestratorMode", "legacy"))},
                    )
            elif self._engine_paused or not auto_start:
                for task in tasks:
                    if task.state == "queued" and not is_rust_lease(task.lease_id) and task.backend != "rust-direct":
                        hold(task.id, "engine_paused" if self._engine_paused else "auto_start_off",
                             "All downloads paused" if self._engine_paused else "Waiting for you to start it")
            # With Rust in charge only what it handed over is started here, which it has already decided.
            if not self._engine_paused and (auto_start or rust_authoritative):
                # PIPE-01 & PIPE-04: Sentinel Part 1 Probe & Staggered Jitter Admission
                pkg_map = self._multipart_package_map(tasks)
                self._release_multipart_probe_lanes(pkg_map, now)
                queues_by_id: dict[str, dict[str, Any] | None] = {}
                dispatched_resolving_by_host: dict[str, int] = {}
                for task in tasks:
                    if task.state != "queued":
                        continue
                    if is_rust_lease(task.lease_id) or task.backend == "rust-direct":
                        continue
                    if rust_authoritative and not rust_handover.runs_here(self, task.id):
                        continue
                    if self._scheduler and self._scheduler.has_job(f"task:{task.id}"):
                        hold(task.id, "download_slot", "Waiting for a download slot")
                        continue
                    if task.id in self._futures and not self._futures[task.id].done():
                        retry_host = (urlsplit(task.source_url or "").hostname or "").lower()
                        cooling = host_control.cooldown(retry_host) if retry_host else None
                        if cooling and cooling[0]:
                            hold(task.id, "host_cooldown", f"{retry_host} cooling down", now + float(cooling[1]))
                        continue
                    qid = task.queue_id or "default"
                    if qid not in queues_by_id:
                        queues_by_id[qid] = self.store.get_queue(qid)
                    queue = queues_by_id[qid]
                    if not queue or not queue.get("enabled") or queue.get("paused"):
                        hold(task.id, "queue_paused", f"Queue “{(queue or {}).get('name') or qid}” is paused")
                        continue
                    if not self._queue_in_window(queue):
                        hold(task.id, "queue_window", f"Waiting for queue “{queue.get('name') or qid}” hours")
                        continue
                    if task.scheduled_at is not None and float(task.scheduled_at) > _svc.time.time():
                        limited = _waits_for_free_limit(task)
                        hold(task.id, "free_limit" if limited else "scheduled",
                             "Waiting for the free limit to end" if limited else "Scheduled", float(task.scheduled_at))
                        continue
                    host = (urlsplit(task.source_url or "").hostname or "").lower()
                    has_direct_plan = bool(
                        self._live_task_urls.get(task.id)
                        or task.resolved
                    )
                    if host:
                        in_cd, remain, cd_reason = host_control.cooldown(host)
                        # Loopback fixture/services are local resources and
                        # must never inherit a persisted internet-host pressure
                        # cooldown from an earlier test or app run.
                        if in_cd and host not in {"localhost", "127.0.0.1", "::1"}:
                            hold(task.id, "host_cooldown", f"{host} cooling down", now + max(0.0, float(remain)))
                            last_warn = self._host_cooldown_warned.get(host, 0.0)
                            if now - last_warn >= 30.0:
                                self._host_cooldown_warned[host] = now
                                telemetry_bus.record(
                                    level="WARNING",
                                    subsystem="engine:queue",
                                    message=f"Deferring task {task.id[:8]} dispatch: {host} in cooldown ({int(remain)}s remaining)",
                                    context={"host": host, "task_id": task.id, "remaining_seconds": round(remain, 1), "reason": cd_reason},
                                )
                            continue
                        # Host-level resolve concurrency limit: allow up to 3 concurrent
                        # resolutions on the same host (coordinated with BrowserSolverDaemon's
                        # 3-lane semaphore and 1.2s launch stagger).
                        # A task that already owns a valid direct URL needs no
                        # challenge or resolve lane and must never be blocked behind
                        # an unrelated needs_user sibling on the same host.
                        if not has_direct_plan:
                            needs_user_tasks = [
                                candidate for candidate in tasks
                                if candidate.id != task.id
                                and candidate.state == "needs_user"
                                and (urlsplit(candidate.source_url or "").hostname or "").lower() == host
                            ]
                            if needs_user_tasks:
                                task_is_mp, task_package, _ = self._task_multipart_info(task)
                                from .multipart_service import _allows_parallel_package_solve
                                authorized_package_solve = bool(
                                    task_is_mp
                                    and task_package in self._armed_packages()
                                    and _allows_parallel_package_solve(self, task)
                                    and all(
                                        self._task_multipart_info(blocker)[1] == task_package
                                        and bool((blocker.user_challenge or {}).get("solver_active"))
                                        for blocker in needs_user_tasks
                                    )
                                )
                                from .http_client import clearance_cache
                                cleared = clearance_cache.get_clearance(host) is not None
                                if not cleared and not authorized_package_solve:
                                    hold(task.id, "captcha_lane", f"Waiting for the CAPTCHA on {host}")
                                    last_warn = self._host_cooldown_warned.get(f"needs_user:{host}", 0.0)
                                    if now - last_warn >= 30.0:
                                        self._host_cooldown_warned[f"needs_user:{host}"] = now
                                        telemetry_bus.record(
                                            level="INFO",
                                            subsystem="engine:queue",
                                            message=f"Deferring task {task.id[:8]} dispatch: {host} has a pending user challenge",
                                            context={"host": host, "task_id": task.id, "reason": "needs_user_on_host"},
                                        )
                                    continue
                                if authorized_package_solve:
                                    telemetry_bus.record(
                                        level="DEBUG",
                                        subsystem="engine:queue",
                                        message=f"Dispatching {task.id[:8]} beside an authorized package solve",
                                        context={
                                            "host": host,
                                            "task_id": task.id,
                                            "package_key": task_package,
                                            "reason": "authorized_package_solver_active",
                                        },
                                    )
                                telemetry_bus.record(
                                    level="DEBUG",
                                    subsystem="engine:queue",
                                    message=(
                                        f"Dispatching task {task.id[:8]} despite a parked challenge on {host}: "
                                        f"cached clearance should resolve it without a new challenge"
                                    ),
                                    context={"host": host, "task_id": task.id, "reason": "host_clearance_cached"},
                                )

                            from .multipart_service import _package_resolve_lane_cap
                            host_resolve_cap = _package_resolve_lane_cap(self, task)
                            resolving_states = {"resolving", "preflight", "needs_user"} if host_resolve_cap <= 1 else {"resolving", "preflight"}
                            resolving_on_host = sum(
                                1 for t in tasks
                                if t.id != task.id
                                and t.state in resolving_states
                                and (urlsplit(t.source_url or "").hostname or "").lower() == host
                            ) + dispatched_resolving_by_host.get(host, 0)
                            if resolving_on_host >= host_resolve_cap and host not in {"127.0.0.1", "localhost", "::1", "0.0.0.0"}:
                                hold(task.id, "resolve_lane", f"Waiting for a {host} slot")
                                last_warn = self._host_cooldown_warned.get(f"resolve:{host}", 0.0)
                                if now - last_warn >= 30.0:
                                    self._host_cooldown_warned[f"resolve:{host}"] = now
                                    telemetry_bus.record(
                                        level="DEBUG",
                                        subsystem="engine:queue",
                                        message=f"Deferring task {task.id[:8]} dispatch: {host} resolve lanes busy ({resolving_on_host})",
                                        context={"host": host, "task_id": task.id, "reason": "resolve_lane_busy",
                                                 "resolving_on_host": resolving_on_host},
                                    )
                                continue
                            dispatched_resolving_by_host[host] = dispatched_resolving_by_host.get(host, 0) + 1
                    self.dispatch("download_task", {"id": task.id})
            if waits != self._queue_waits:
                self._queue_waits = waits
                self._live_progress_rev += 1

            # Startup & Stall Watchdog (checks every 2s, triggers warnings at >= 15s)
            if now - last_watchdog_check >= 2.0:
                last_watchdog_check = now
                # Open an upward concurrency probe on any storage host that is
                # saturated with work waiting behind it. Without this the
                # verified ceiling can only ever fall, never rise.
                # Per-host stream table, once per tick. Without it a run can
                # only be reconstructed from per-download logs after the fact,
                # and questions like "were three streams really transferring?"
                # cannot be answered live. Cheap: one record per active host.
                stalled_by_host: dict[str, list[str]] = {}
                server_samples: list[ServerSample] = []
                for shost, shost_streams in list(self.storage_concurrency._active_streams.items()):
                    if not shost_streams:
                        continue
                    sample = self.storage_concurrency.sample_host_goodput(shost, now=now)
                    stalled_ids = self.storage_concurrency.check_zero_byte_stalls(shost)
                    stalled_by_host[shost] = stalled_ids
                    rows = [
                        {"stream": row["stream"],
                         "bytes": row["bytes"],
                         "interval_bytes": row["interval_bytes"],
                         "interval_seconds": round(float(row["interval_seconds"]), 6),
                         "mb_s": round(float(row["speed_bps"]) / (1024 * 1024), 2)}
                        for row in sample["streams"]
                    ]
                    productive = int(sample["productive"])
                    aggregate_bps = float(sample["aggregate_speed_bps"])
                    aggregate_mb = round(aggregate_bps / (1024 * 1024), 2)
                    provider_for_host = getattr(self, "_active_host_provider", {}).get(shost)
                    if provider_for_host and hasattr(self.resources, "resize_item_slot"):
                        server_samples.append(ServerSample(
                            shost, provider_for_host, len(rows), aggregate_bps, len(stalled_ids)))
                    if productive:
                        host_control.transfer_progressing(shost)
                    telemetry_bus.record(
                        level="DEBUG",
                        subsystem="engine:concurrency",
                        message=(
                            f"[HOST_STREAM_TABLE] {shost}: {len(rows)} open, {productive} productive, "
                            f"{aggregate_mb} MB/s aggregate"
                        ),
                        context={"host": shost, "open": len(rows), "productive": productive,
                                 "aggregate_mb_s": aggregate_mb,
                                 "limit": self.storage_concurrency.get_limit(shost),
                                 "streams": rows},
                        tier="engine",
                    )
                if server_samples:
                    update_provider_widths(server_samples, self.resources, host_control)
                try:
                    self.storage_concurrency.reconsider_limits()
                except Exception as exc:
                    telemetry_bus.record(
                        level="WARNING",
                        subsystem="engine:concurrency",
                        message=f"[STORAGE_PROBE_FAILED] Concurrency probe pass failed: {exc}",
                        context={"error": str(exc)[:300]},
                    )
                # PIPE-06: restart streams that are genuinely dead, at most once each.
                #
                # This deliberately does NOT touch the host's ceiling. A slow
                # lane is a normal DataNodes serving state, and treating it as
                # proof the host only serves one connection is what collapsed
                # multipart packages to a single stream: the ceiling was
                # demoted to the productive count and then locked, so every
                # later part waited its turn for no reason. Genuine refusal to
                # serve arrives as 429/403 and is handled by the breaker.
                for shost in list(self.storage_concurrency._active_streams.keys()):
                    stalled_ids = stalled_by_host.get(shost)
                    if stalled_ids is None:
                        stalled_ids = self.storage_concurrency.check_zero_byte_stalls(shost)
                    for stalled_id in stalled_ids:
                        target_task_id = stalled_id.split(":")[0]
                        stalled_task = self.store.get(target_task_id)
                        if stalled_task and is_rust_lease(stalled_task.lease_id):
                            continue
                        if stalled_task and stalled_task.state == "downloading":
                            productive_c = self.storage_concurrency.productive_stream_count(shost)
                            telemetry_bus.record(
                                level="WARN",
                                subsystem="engine:storage_concurrency",
                                message=(
                                    f"[STORAGE_HOST_STALL_DROPPED] {shost} stream made no progress "
                                    f"(<0.5MB/s sustained past the grace period while {productive_c} "
                                    f"sibling(s) transferred); restarting it once, host ceiling unchanged"
                                ),
                                context={"task_id": target_task_id, "stream_id": stalled_id,
                                         "storage_host": shost, "productive_streams": productive_c},
                                tier="engine",
                            )
                            if target_task_id in self._controls:
                                self._controls[target_task_id].cancel.set()
                                self._controls.pop(target_task_id, None)
                            self._futures.pop(target_task_id, None)
                            stalled_task.state = "queued"
                            stalled_task.error = f"{shost} stream made no progress; queued for one retry"
                            self.store.save(stalled_task)
                            self._transition(stalled_task, "queued", "TaskQueued", "Restarted dead stream")
                            self.storage_concurrency.unregister_stream(shost, stalled_id)
                check_stall_watchdog(self, tasks, now)

            wait_seconds = 15.0 if not tasks else 0.5
            if self._pump_event is not None:
                try:
                    await asyncio.wait_for(self._pump_event.wait(), timeout=wait_seconds)
                except asyncio.TimeoutError:
                    pass
            else:
                await asyncio.sleep(wait_seconds)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            telemetry_bus.record(
                level="WARN",
                subsystem="engine:queue",
                message=f"[PUMP_LOOP_ERROR] Scheduler pump tick failed: {exc}",
                context={"error": str(exc)[:300], "error_type": type(exc).__name__},
            )
            await asyncio.sleep(1)

def _is_active_hoster_timer(task: DownloadTask) -> bool:
    """True while a resolving task is legitimately waiting out a hoster countdown timer."""
    if task.state != "resolving" or task.stage != "hoster_wait_timer":
        return False
    detail = task.stage_detail if isinstance(task.stage_detail, dict) else {}
    timer_ends = detail.get("timer_ends_at")
    if timer_ends is not None:
        try:
            return time.time() <= float(timer_ends) + 15.0
        except (TypeError, ValueError):
            pass
    countdown = detail.get("countdown_seconds")
    if countdown is not None:
        try:
            return float(countdown) > 0
        except (TypeError, ValueError):
            pass
    return True


def check_stall_watchdog(self, tasks: list[DownloadTask], now: float) -> None:
    """Emit WARN telemetry if a task lingers in a non-streaming active state without progressing."""
    for task in tasks:
        if is_rust_lease(task.lease_id) or task.backend == "rust-direct":
            self._stall_watchdog_state.pop(task.id, None)
            continue
        if (task.state == "downloading" and (task.stage_detail or {}).get("transfer_phase") == "waiting_slot"
                or task.state == "queued" and task.id in self._queue_waits
                or _is_active_hoster_timer(task)):
            self._stall_watchdog_state.pop(task.id, None)
        elif task.state in {"queued", "resolving", "preflight", "downloading", "retrying"}:
            st_info = self._stall_watchdog_state.get(task.id)
            if not st_info or st_info[0] != task.state:
                self._stall_watchdog_state[task.id] = (task.state, now, 0.0)
            else:
                last_st, enter_time, last_warn = st_info
                elapsed = now - enter_time
                if elapsed >= 15.0:
                    is_stalled = False
                    reason = ""
                    if task.state in {"queued", "resolving", "preflight", "retrying"}:
                        is_stalled = True
                        reason = task.error or task.paused_reason or f"Waiting in {task.state} state"
                    elif (
                        task.state == "downloading"
                        and (task.completed_bytes or 0) == 0
                        and (task.speed_bytes_per_second or 0) == 0
                        and not (isinstance(task.user_challenge, dict) and task.user_challenge.get("waiting_storage_slot"))
                    ):
                        is_stalled = True
                        reason = "Admitted transport has not received its first byte"

                    if is_stalled and (now - last_warn >= 30.0 or last_warn == 0.0):
                        self._stall_watchdog_state[task.id] = (last_st, enter_time, now)
                        telemetry_bus.record(
                            level="WARN",
                            subsystem="engine:transfer",
                            message=f"[STALL DETECTED] Task '{task.display_name or task.source_url}' has not started transferring after {int(elapsed)}s. State: {task.state}. Reason: {reason}",
                            context={
                                "task_id": task.id,
                                "url": task.source_url,
                                "state": task.state,
                                "stage": task.stage,
                                "elapsed_seconds": int(elapsed),
                                "provider": task.provider,
                                "error": task.error,
                            },
                        )
        elif task.id in self._stall_watchdog_state:
            del self._stall_watchdog_state[task.id]


async def enqueue_task(
    self,
    task_id: str,
    secrets: dict[str, str],
    control: _TaskControl,
    backend_name: str,
    group: str,
) -> None:
    if self._scheduler is None:
        raise RuntimeError("transfer scheduler is not ready")
    task = self.store.get(task_id)
    if task is not None and rust_handover.belongs_to_rust(self, task):
        telemetry_bus.record(
            level="WARN",
            subsystem="engine:coexistence",
            message=f"[PYTHON_ENQUEUE_GUARD_BLOCKED] Refusing to enqueue Rust-owned task {task_id}",
            context={
                "task_id": task_id,
                "lease_id": task.lease_id,
                "state": task.state,
                "scheduler_owner": getattr(self, "_scheduler_owner", "python"),
            },
        )
        return
    # Demote chronically retrying tasks into a penalty tier so a single
    # flapping task cannot starve healthy sibling parts in the same group.
    base_priority = -(int(task.priority or 0)) if task else 0
    penalty_tier = min(4, int(task.retry_count or 0)) if task else 0
    async def _guarded_run() -> None:
        try:
            await self._run_task_async(task_id, secrets, control, backend_name)
        finally:
            self.resources.disk_ledger.release(task_id)

    await self._scheduler.submit(
        group,
        _guarded_run,
        priority=base_priority + penalty_tier * 100,
        dedupe_key=f"task:{task_id}",
    )

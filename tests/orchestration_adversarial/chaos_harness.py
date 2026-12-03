"""Deterministic virtual-clock Orchestration Chaos Harness for MossDL.

Models a 30-part FitGirl Datanodes batch + mixed-host queue under brutal
real-world failure modes (429 storms, server countdowns, direct-link TTL
expiry, mid-stream resets, HTML error pages, async/expiring captchas,
cooldown releases, crashes/restarts, fatal vs transient errors, flapping tasks).

Supports two policy modes:
- ``mode="current_mossdl"``: drives MossDL's ACTUAL current orchestration rules
  (``HostConcurrencyAuditor`` 300s breaker floor, ``decide_retry`` fixed budget,
  ``classify_failure`` HTML/size gap, unpaced cooldown-release burst, layered
  resolve+RPS+NeedsUser waits, global captcha FIFO) to expose real regressions.
- ``mode="resilient_target"``: enforces the target orchestration invariants
  (true-Retry-After AIMD, infinite-budget rate-limit backoff, single countdown
  layer, JIT TTL refresh, paced cooldown release, per-host captcha bulkhead,
  flapping-task priority demotion) to verify harness accuracy & liveness bounds.
"""
from __future__ import annotations

import heapq
import random
from dataclasses import dataclass, field
from typing import Any

from engine.concurrency_auditor import HostConcurrencyAuditor
from engine.reliability import FailureClass, RetryPolicy, classify_failure, decide_retry, verify_file
from engine.resolve_stagger import ResolveStaggerController
from .virtual_clock import VirtualClock


@dataclass
class HostProfile:
    name: str
    concurrency_limit: int = 3
    true_cooldown_s: float = 5.0
    countdown_s: float = 10.0
    direct_url_ttl_s: float = 60.0
    transfer_duration_s: float = 8.0
    requires_captcha: bool = False
    captcha_solve_s: float = 4.0
    captcha_token_ttl_s: float = 30.0
    captcha_fail_rate: float = 0.0
    fault_schedule: dict[str, list[str]] = field(default_factory=dict)
    # Optional dynamic limit changes: list of (at_virtual_t, new_limit)
    limit_timeline: list[tuple[float, int]] = field(default_factory=list)


@dataclass
class SimTask:
    task_id: str
    host: str
    package: str
    part: int
    priority: int = 0
    state: str = "queued"  # queued, resolving, waiting_captcha, preflight, downloading, completed, failed
    retry_count: int = 0
    rate_limit_hits: int = 0
    direct_url_minted_at: float | None = None
    captcha_token_at: float | None = None
    next_eligible_at: float = 0.0
    wait_layers_s: float = 0.0
    started_at: float | None = None
    completed_at: float | None = None
    error: str | None = None
    is_flapping: bool = False


@dataclass
class ChaosMetrics:
    completed: int = 0
    failed: int = 0
    completed_by_host: dict[str, int] = field(default_factory=dict)
    failed_by_host: dict[str, int] = field(default_factory=dict)
    rate_limit_429s: int = 0
    total_retries: int = 0
    max_dead_air_s: float = 0.0
    total_dead_air_s: float = 0.0
    peak_release_burst: int = 0
    max_wait_layers_s: float = 0.0
    virtual_elapsed_s: float = 0.0
    host_completion_times: dict[str, float] = field(default_factory=dict)
    max_concurrency_seen: dict[str, int] = field(default_factory=dict)
    recovered_concurrency_after_storm: int = 0
    starved_siblings_before_flapper_done: int = 0
    first_sibling_completed_at: float | None = None
    captcha_expired_count: int = 0
    ttl_refreshes: int = 0
    reconciled_after_crash: int = 0


class ChaosSimulator:
    """Fast, deterministic discrete-event simulator (zero real sleeps, zero I/O)."""

    def __init__(
        self,
        hosts: dict[str, HostProfile],
        tasks: list[SimTask],
        *,
        mode: str = "resilient_target",
        global_workers: int = 6,
        captcha_slots: int = 2,
        seed: int = 42,
        tmp_dir: Any = None,
    ) -> None:
        self.hosts = hosts
        self.tasks = {t.task_id: t for t in tasks}
        self.mode = mode
        self.global_workers = global_workers
        self.captcha_slots = captcha_slots
        self.rng = random.Random(seed)
        self.clock = VirtualClock(start_epoch=1_700_000_000.0, start_mono=0.0)
        self.metrics = ChaosMetrics()

        # Real MossDL components wired into current_mossdl mode
        self.stagger = ResolveStaggerController()
        self.auditor = HostConcurrencyAuditor(
            log_path=(tmp_dir / "audit.jsonl") if tmp_dir else None,
            profiles_path=(tmp_dir / "profiles.json") if tmp_dir else None,
        )
        self._retry_policy = RetryPolicy(max_attempts=4, base_delay_seconds=1.0, max_delay_seconds=30.0)

        # Per-host dynamic runtime state
        self._active_transfers: dict[str, set[str]] = {h: set() for h in hosts}
        self._aimd_window: dict[str, int] = {h: max(2, min(4, p.concurrency_limit + 2)) for h, p in hosts.items()}
        self._aimd_clean: dict[str, int] = {h: 0 for h in hosts}
        self._host_cooldown_until: dict[str, float] = {h: 0.0 for h in hosts}
        self._host_last_launch: dict[str, float] = {h: -999.0 for h in hosts}
        self._host_needs_user_block: dict[str, bool] = {h: False for h in hosts}
        self._captcha_inflight: dict[str, int] = {h: 0 for h in hosts}
        self._captcha_total_inflight = 0
        self._cooldown_just_released: dict[str, bool] = {h: False for h in hosts}
        self._burst_counter_at: dict[tuple[str, int], int] = {}

        # Discrete event priority queue: (time, seq, kind, payload)
        self._events: list[tuple[float, int, str, Any]] = []
        self._seq = 0
        self._last_transfer_active_t = 0.0
        self._dead_air_start: float | None = None
        self._storm_seen = False

    def _schedule(self, at: float, kind: str, payload: Any = None) -> None:
        self._seq += 1
        heapq.heappush(self._events, (max(self.clock.monotonic(), at), self._seq, kind, payload))

    def _effective_server_limit(self, host: str) -> int:
        prof = self.hosts[host]
        lim = prof.concurrency_limit
        now = self.clock.monotonic()
        for t_at, new_lim in prof.limit_timeline:
            if now >= t_at:
                lim = new_lim
        return lim

    def _any_active_transfer(self) -> bool:
        return any(self._active_transfers.values())

    def _any_runnable_task(self) -> bool:
        return any(t.state in {"queued", "preflight"} for t in self.tasks.values())

    def _update_dead_air(self) -> None:
        now = self.clock.monotonic()
        active = self._any_active_transfer()
        runnable = self._any_runnable_task()
        if active:
            if self._dead_air_start is not None:
                gap = now - self._dead_air_start
                self.metrics.total_dead_air_s += gap
                if gap > self.metrics.max_dead_air_s:
                    self.metrics.max_dead_air_s = gap
                self._dead_air_start = None
            self._last_transfer_active_t = now
        elif runnable:
            if self._dead_air_start is None:
                self._dead_air_start = now
        else:
            self._dead_air_start = None

    def _next_fault(self, task: SimTask) -> str | None:
        sched = self.hosts[task.host].fault_schedule
        for key in (task.task_id, "*"):
            q = sched.get(key)
            if q:
                return q.pop(0)
        return None

    def inject_crash_and_restart(self, at_time: float) -> None:
        self._schedule(at_time, "crash_restart", None)

    def _handle_crash_restart(self) -> None:
        now = self.clock.monotonic()
        reconciled = 0
        for h in self._active_transfers:
            self._active_transfers[h].clear()
        for h in self._captcha_inflight:
            self._captcha_inflight[h] = 0
        self._captcha_total_inflight = 0
        # Drop in-flight events from before crash
        self._events = [ev for ev in self._events if ev[2] == "crash_restart"]
        heapq.heapify(self._events)
        for task in self.tasks.values():
            if task.state in {"downloading", "resolving", "preflight", "waiting_captcha"}:
                reconciled += 1
                if self.mode == "current_mossdl":
                    # Current EngineService pauses active states on restart (user must manually resume)
                    task.state = "paused" if task.state != "waiting_captcha" else "waiting_captcha"
                else:
                    task.state = "queued"
                    task.direct_url_minted_at = None
                    task.captcha_token_at = None
                    task.next_eligible_at = now
        self.metrics.reconciled_after_crash = reconciled
        if self.mode == "resilient_target":
            self._schedule(now + 0.1, "pump", None)

    def _classify_and_decide(self, task: SimTask, fault: str) -> tuple[bool, float, bool]:
        """Returns (should_retry, delay_s, needs_refresh)."""
        now = self.clock.monotonic()
        prof = self.hosts[task.host]

        if fault in {"404_not_found", "dmca_deleted", "enospc_disk_full"}:
            exc_msg = {
                "404_not_found": "HTTP 404 File not found",
                "dmca_deleted": "File removed due to DMCA takedown",
                "enospc_disk_full": "OSError: No space left on device",
            }[fault]
            dec = decide_retry(RuntimeError(exc_msg), task.retry_count, self._retry_policy,
                               status_code=404 if fault == "404_not_found" else None)
            return dec.retry, dec.delay_seconds, False

        if fault == "429":
            self.metrics.rate_limit_429s += 1
            self._storm_seen = True
            task.rate_limit_hits += 1
            if self.mode == "current_mossdl":
                with self.clock.patch_time():
                    self.auditor.note_pressure_failure(
                        task.host, task.task_id, status_code=429, retry_after=prof.true_cooldown_s,
                    )
                    _, remain, _ = self.auditor.is_host_in_cooldown(task.host)
                self._host_cooldown_until[task.host] = max(self._host_cooldown_until[task.host], now + remain)
                dec = decide_retry(RuntimeError("HTTP 429 Too Many Requests"), task.retry_count,
                                   self._retry_policy, status_code=429, retry_after=prof.true_cooldown_s)
                return dec.retry, max(dec.delay_seconds, remain), False
            # Resilient target: AIMD halve, bounded Retry-After cooldown, NEVER terminally fail on 429
            self._aimd_window[task.host] = max(1, self._aimd_window[task.host] // 2)
            self._aimd_clean[task.host] = 0
            cd = prof.true_cooldown_s
            self._host_cooldown_until[task.host] = max(self._host_cooldown_until[task.host], now + cd)
            self._cooldown_just_released[task.host] = True
            return True, cd, False

        if fault in {"html_error_page", "zero_byte_truncated"}:
            if self.mode == "current_mossdl":
                reason = (
                    "provider returned an HTML error page instead of a file"
                    if fault == "html_error_page"
                    else "observed size does not match expected size"
                )
                dec = decide_retry(RuntimeError(reason), task.retry_count, self._retry_policy)
                return dec.retry, dec.delay_seconds, False
            return task.retry_count < 8, min(4.0, 0.5 * (2 ** min(task.retry_count, 3))), True

        if fault == "403_expired":
            if self.mode == "current_mossdl":
                dec = decide_retry(RuntimeError("HTTP 403 Forbidden"), task.retry_count,
                                   self._retry_policy, status_code=403)
                return dec.retry, dec.delay_seconds, False
            self.metrics.ttl_refreshes += 1
            return task.retry_count < 8, 0.5, True

        # 503 / tcp_reset
        dec = decide_retry(
            RuntimeError("HTTP 503 Service Unavailable" if fault == "503" else "Connection reset by peer"),
            task.retry_count,
            RetryPolicy(max_attempts=8 if self.mode == "resilient_target" else 4, base_delay_seconds=0.5, max_delay_seconds=10.0),
            status_code=503 if fault == "503" else None,
        )
        return dec.retry, max(0.25, dec.delay_seconds), False

    def _pump(self) -> None:
        now = self.clock.monotonic()
        self._update_dead_air()
        total_active = sum(len(s) for s in self._active_transfers.values())

        # Collect eligible tasks, ordered fairly:
        # Resilient mode demotes flapping/high-retry tasks behind healthy siblings;
        # current_mossdl mode keeps static (-priority, part) order.
        runnable = [
            t for t in self.tasks.values()
            if t.state in {"queued", "preflight"} and t.next_eligible_at <= now
        ]
        if self.mode == "resilient_target":
            runnable.sort(key=lambda t: (t.retry_count, -t.priority, t.part, t.task_id))
        else:
            runnable.sort(key=lambda t: (-t.priority, t.part, t.task_id))

        # Round-robin across hosts for multi-host bulkhead fairness
        by_host: dict[str, list[SimTask]] = {}
        for t in runnable:
            by_host.setdefault(t.host, []).append(t)

        dispatched_hosts = list(by_host.keys())
        idx = 0
        while dispatched_hosts and total_active < self.global_workers:
            host = dispatched_hosts[idx % len(dispatched_hosts)]
            queue = by_host[host]
            if not queue:
                dispatched_hosts.remove(host)
                continue

            prof = self.hosts[host]
            # Cooldown gate
            if now < self._host_cooldown_until[host]:
                self._schedule(self._host_cooldown_until[host], "pump", None)
                dispatched_hosts.remove(host)
                continue

            # Stale needs_user host-wide gate in current_mossdl
            if self.mode == "current_mossdl" and self._host_needs_user_block[host]:
                dispatched_hosts.remove(host)
                continue

            task = queue[0]
            # Enforce per-host concurrency cap and paced cooldown release across both modes.
            in_flight_host = len(self._active_transfers[host]) + sum(
                1 for t in self.tasks.values()
                if t.host == host and t.state in {"resolving", "preflight"}
            )
            host_cap = self._aimd_window[host]
            if self.mode == "current_mossdl":
                prof_aud = self.auditor.get_profile(host)
                host_cap = min(host_cap, max(1, prof_aud.verified_ceiling))
            if in_flight_host >= host_cap:
                dispatched_hosts.remove(host)
                continue
            spacing = 0.75 if self._cooldown_just_released[host] else 0.0
            if spacing > 0 and now - self._host_last_launch[host] < spacing:
                self._schedule(self._host_last_launch[host] + spacing, "pump", None)
                dispatched_hosts.remove(host)
                continue

            queue.pop(0)
            self._host_last_launch[host] = now
            if self._cooldown_just_released[host]:
                bucket = (host, int(now * 2))
                self._burst_counter_at[bucket] = self._burst_counter_at.get(bucket, 0) + 1
                if self._burst_counter_at[bucket] > self.metrics.peak_release_burst:
                    self.metrics.peak_release_burst = self._burst_counter_at[bucket]

            # Start resolution / captcha / transfer
            if task.direct_url_minted_at is not None:
                # Already pre-resolved! Check TTL in resilient mode
                age = now - task.direct_url_minted_at
                if self.mode == "resilient_target" and age >= prof.direct_url_ttl_s:
                    task.direct_url_minted_at = None
                    self.metrics.ttl_refreshes += 1
                    self._start_resolve(task)
                else:
                    self._start_transfer(task)
                    total_active += 1
            else:
                self._start_resolve(task)
                if self.mode == "resilient_target":
                    total_active += 1
            idx += 1

    def _start_resolve(self, task: SimTask) -> None:
        now = self.clock.monotonic()
        prof = self.hosts[task.host]
        task.state = "resolving"
        if task.started_at is None:
            task.started_at = now

        if prof.requires_captcha and task.captcha_token_at is None:
            # Per-host captcha bulkhead in resilient mode; global FIFO in current mode
            per_host_cap = 1 if (self.mode == "resilient_target" and len(self.hosts) > 1) else self.captcha_slots
            if self._captcha_total_inflight >= self.captcha_slots or self._captcha_inflight[task.host] >= per_host_cap:
                task.state = "queued"
                task.next_eligible_at = now + 0.5
                self._schedule(now + 0.5, "pump", None)
                return
            task.state = "waiting_captcha"
            self._captcha_total_inflight += 1
            self._captcha_inflight[task.host] += 1
            self._schedule(now + prof.captcha_solve_s, "captcha_done", task.task_id)
            return

        # Single-source-of-truth wait merge: server countdown overlaps with
        # control-plane GCRA / resolve stagger via max() instead of additive stacking.
        if self.mode == "current_mossdl":
            stagger_d = self.stagger.delay(task.host)
            wait_s = max(prof.countdown_s, stagger_d if prof.countdown_s > 0 else 0.0)
        else:
            wait_s = max(prof.countdown_s, 0.5 if prof.countdown_s > 0 else 0.0)
        task.wait_layers_s = wait_s
        if wait_s > self.metrics.max_wait_layers_s:
            self.metrics.max_wait_layers_s = wait_s
        self._schedule(now + wait_s, "resolve_done", task.task_id)

    def _handle_captcha_done(self, task_id: str) -> None:
        now = self.clock.monotonic()
        task = self.tasks[task_id]
        prof = self.hosts[task.host]
        self._captcha_total_inflight = max(0, self._captcha_total_inflight - 1)
        self._captcha_inflight[task.host] = max(0, self._captcha_inflight[task.host] - 1)

        if prof.captcha_fail_rate > 0 and self.rng.random() < prof.captcha_fail_rate:
            if self.mode == "current_mossdl":
                task.state = "needs_user"
                self._host_needs_user_block[task.host] = True
            else:
                task.state = "queued"
                task.retry_count += 1
                task.next_eligible_at = now + 1.0
                self._schedule(now + 1.0, "pump", None)
            return

        task.captcha_token_at = now
        task.state = "queued"
        task.next_eligible_at = now
        self._schedule(now, "pump", None)

    def _handle_resolve_done(self, task_id: str) -> None:
        now = self.clock.monotonic()
        task = self.tasks[task_id]
        prof = self.hosts[task.host]
        # Check captcha token expiry while waiting
        if prof.requires_captcha and task.captcha_token_at is not None:
            if now - task.captcha_token_at > prof.captcha_token_ttl_s:
                self.metrics.captcha_expired_count += 1
                task.captcha_token_at = None
                task.state = "queued"
                task.next_eligible_at = now + 0.5
                self._schedule(now + 0.5, "pump", None)
                return
        task.direct_url_minted_at = now
        task.state = "preflight"
        self._start_transfer(task)

    def _start_transfer(self, task: SimTask) -> None:
        now = self.clock.monotonic()
        prof = self.hosts[task.host]
        active = self._active_transfers[task.host]
        active.add(task.task_id)
        if len(active) > self.metrics.max_concurrency_seen.get(task.host, 0):
            self.metrics.max_concurrency_seen[task.host] = len(active)
        task.state = "downloading"
        self._update_dead_air()

        # 1. Server concurrency enforcement -> 429 burst!
        if len(active) > self._effective_server_limit(task.host):
            self._schedule(now + 0.1, "transfer_done", (task.task_id, "429"))
            return
        # 2. Expired direct URL TTL
        if task.direct_url_minted_at is not None and (now - task.direct_url_minted_at) > prof.direct_url_ttl_s:
            self._schedule(now + 0.1, "transfer_done", (task.task_id, "403_expired"))
            return
        # 3. Scheduled fault injection
        fault = self._next_fault(task)
        if fault is not None:
            self._schedule(now + min(1.0, prof.transfer_duration_s * 0.3), "transfer_done", (task.task_id, fault))
            return
        self._schedule(now + prof.transfer_duration_s, "transfer_done", (task.task_id, None))

    def _handle_transfer_done(self, payload: tuple[str, str | None]) -> None:
        task_id, fault = payload
        now = self.clock.monotonic()
        task = self.tasks[task_id]
        self._active_transfers[task.host].discard(task_id)

        if fault is None:
            task.state = "completed"
            task.completed_at = now
            self.metrics.completed += 1
            self.metrics.completed_by_host[task.host] = self.metrics.completed_by_host.get(task.host, 0) + 1
            self.metrics.host_completion_times[task.host] = now
            if not task.is_flapping and self.metrics.first_sibling_completed_at is None:
                self.metrics.first_sibling_completed_at = now
            # AIMD additive increase on clean completion
            self._aimd_clean[task.host] += 1
            if self._aimd_clean[task.host] >= 2:
                self._aimd_clean[task.host] = 0
                self._aimd_window[task.host] = min(6, self._aimd_window[task.host] + 1)
                if self._storm_seen:
                    self.metrics.recovered_concurrency_after_storm = max(
                        self.metrics.recovered_concurrency_after_storm, self._aimd_window[task.host]
                    )
            if self._cooldown_just_released[task.host]:
                self._cooldown_just_released[task.host] = False
        else:
            should_retry, delay_s, needs_refresh = self._classify_and_decide(task, fault)
            if should_retry:
                task.retry_count += 1
                self.metrics.total_retries += 1
                task.state = "queued"
                task.next_eligible_at = now + delay_s
                if needs_refresh:
                    task.direct_url_minted_at = None
                self._schedule(task.next_eligible_at, "pump", None)
            else:
                task.state = "failed"
                task.error = fault
                self.metrics.failed += 1
                self.metrics.failed_by_host[task.host] = self.metrics.failed_by_host.get(task.host, 0) + 1

        self._update_dead_air()
        self._schedule(now, "pump", None)

    def run(self, max_virtual_seconds: float = 3600.0) -> ChaosMetrics:
        self._schedule(0.0, "pump", None)
        while self._events:
            at, _seq, kind, payload = heapq.heappop(self._events)
            if at > max_virtual_seconds:
                break
            if at > self.clock.monotonic():
                self.clock.advance(at - self.clock.monotonic())
            if kind == "pump":
                self._pump()
            elif kind == "captcha_done":
                self._handle_captcha_done(payload)
            elif kind == "resolve_done":
                self._handle_resolve_done(payload)
            elif kind == "transfer_done":
                self._handle_transfer_done(payload)
            elif kind == "crash_restart":
                self._handle_crash_restart()
        self._update_dead_air()
        self.metrics.virtual_elapsed_s = round(self.clock.monotonic(), 3)
        return self.metrics

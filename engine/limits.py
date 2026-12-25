from __future__ import annotations

import asyncio
import errno
import logging
import math
import random
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

from .admission_queue import AdmissionQueue
from .errors import DownloadCanceled, DownloadPaused, NeedsUser
from .reliability import FailureClass, classify_failure, is_disk_space_error
from .storage_concurrency import ResizableSemaphore

logger = logging.getLogger(__name__)


def normalize_bandwidth_rate(value: object, *, unit: str = "bytes_per_second") -> int:
    """Normalize every limiter input to an integer byte-per-second rate.

    ``0`` is the only unlimited value. UI-facing MiB/s values must opt into
    the explicit binary conversion instead of being passed as an ambiguous
    number of bytes or bits.
    """
    if unit not in {"bytes_per_second", "mebibytes_per_second"}:
        raise ValueError("bandwidth unit must be bytes_per_second or mebibytes_per_second")
    if value is None:
        return 0
    if isinstance(value, bool):
        raise ValueError("bandwidth rate must be numeric")
    try:
        decimal = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError("bandwidth rate must be numeric") from None
    if not decimal.is_finite() or decimal < 0:
        raise ValueError("bandwidth rate must be finite and non-negative")
    if unit == "mebibytes_per_second":
        decimal *= 1024 * 1024
    if decimal != decimal.to_integral_value():
        raise ValueError("bandwidth rate must resolve to whole bytes per second")
    return int(decimal)


def is_local_outcome(error: BaseException) -> bool:
    """True when a transfer ended for a reason the host had no part in.

    Pausing, cancelling, waiting on the user, losing the local sidecar and a
    full disk say nothing about what the host will accept, so they must not
    shrink its concurrency or start a cooldown.
    """
    from .rust_session import CoreUnavailable
    if isinstance(error, (asyncio.CancelledError, GeneratorExit, DownloadPaused,
                          DownloadCanceled, NeedsUser, CoreUnavailable)):
        return True
    return is_disk_space_error(error)


class AdmissionAborted(RuntimeError):
    """The caller stopped waiting before a transfer slot became free."""


class AdaptivePermit:
    def __init__(self, controller: "AdaptiveTransferController", key: str) -> None:
        self.controller, self.key, self.started = controller, key, time.monotonic()
        self._released = False

    def finish(self, success: bool = True, *, status_code: int | None = None,
               retry_after: float | None = None) -> None:
        if not self._released:
            self._released = True
            self.controller.finish(self, success, status_code=status_code, retry_after=retry_after,
                                   elapsed=time.monotonic() - self.started)

    def abandon(self) -> None:
        """Give the slot back without scoring the host: it never failed us."""
        if not self._released:
            self._released = True
            self.controller.release(self)

    def settle(self, error: BaseException | None) -> None:
        """Release with the outcome `error` implies for the host."""
        if error is None:
            self.finish(True)
        elif is_local_outcome(error) or classify_failure(error) == FailureClass.QUOTA:
            self.abandon()
        else:
            self.finish(False, status_code=getattr(error, "status_code", None),
                        retry_after=getattr(error, "retry_after", None))

    def __enter__(self) -> "AdaptivePermit":
        return self

    def __exit__(self, exc_type, _value, _traceback) -> None:
        self.settle(_value)


# Quiet time after which a reduced concurrency is raised by one again.
RECOVERY_SECONDS = 20.0


class AdaptiveTransferController:
    """Shared AIMD admission and launch pacing for plugin calls and transfers."""

    def __init__(self, global_concurrency: int = 8, default_concurrency: int = 2) -> None:
        self.global_concurrency = max(1, int(global_concurrency))
        self.default_concurrency = max(1, int(default_concurrency))
        self._condition = threading.Condition()
        self._global_in_flight = 0
        self._states: dict[str, dict[str, float | int]] = {}

    def configure(self, key: str, *, ceiling: int | None = None,
                  requests_per_second: float | None = None,
                  initial_concurrency: int | None = None) -> None:
        with self._condition:
            is_new = key not in self._states
            state = self._states.setdefault(key, {
                "concurrency": self.default_concurrency,
                "ceiling": self.default_concurrency,
                "rps": 0.0,
                "in_flight": 0,
                "successes": 0,
                "failures": 0,
                "cooldown_until": 0.0,
                "next_start": 0.0,
                "ewma_latency": 0.0,
                "changed_at": time.monotonic(),
            })
            if ceiling is not None:
                state["ceiling"] = max(1, int(ceiling))
                state["concurrency"] = min(int(state["concurrency"]), int(state["ceiling"]))
            if is_new and initial_concurrency is not None:
                state["concurrency"] = min(
                    int(state["ceiling"]), max(1, int(initial_concurrency)))
            if requests_per_second is not None:
                state["rps"] = max(0.0, float(requests_per_second))

    def try_acquire(self, key: str, *, ceiling: int | None = None,
                    requests_per_second: float | None = None,
                    initial_concurrency: int | None = None) -> AdaptivePermit | None:
        """Non-blocking fast path when a permit is immediately available."""
        self.configure(
            key,
            ceiling=ceiling,
            requests_per_second=requests_per_second,
            initial_concurrency=initial_concurrency,
        )
        with self._condition:
            state = self._states[key]
            now = time.monotonic()
            self._recover(state, now)
            slot_ready = int(state["in_flight"]) < int(state["concurrency"]) and self._global_in_flight < self.global_concurrency
            start_ready = max(float(state["cooldown_until"]), float(state["next_start"])) <= now
            if slot_ready and start_ready:
                state["in_flight"] = int(state["in_flight"]) + 1
                self._global_in_flight += 1
                rps = float(state["rps"])
                state["next_start"] = now + (1.0 / rps if rps > 0 else 0.0)
                return AdaptivePermit(self, key)
        return None

    def acquire(self, key: str, *, ceiling: int | None = None,
                requests_per_second: float | None = None,
                initial_concurrency: int | None = None,
                abort: threading.Event | None = None) -> AdaptivePermit:
        self.configure(
            key,
            ceiling=ceiling,
            requests_per_second=requests_per_second,
            initial_concurrency=initial_concurrency,
        )
        with self._condition:
            state = self._states[key]
            while True:
                if abort is not None and abort.is_set():
                    raise AdmissionAborted(f"stopped waiting for a transfer slot: {key}")
                now = time.monotonic()
                self._recover(state, now)
                slot_ready = int(state["in_flight"]) < int(state["concurrency"]) and self._global_in_flight < self.global_concurrency
                start_ready = max(float(state["cooldown_until"]), float(state["next_start"])) <= now
                if slot_ready and start_ready:
                    state["in_flight"] = int(state["in_flight"]) + 1
                    self._global_in_flight += 1
                    rps = float(state["rps"])
                    state["next_start"] = now + (1.0 / rps if rps > 0 else 0.0)
                    return AdaptivePermit(self, key)
                waits = [0.05]
                if not slot_ready:
                    waits.append(0.1)
                waits.append(max(0.0, float(state["cooldown_until"]) - now))
                waits.append(max(0.0, float(state["next_start"]) - now))
                self._condition.wait(timeout=min(max(waits), 2.0))

    @staticmethod
    def _recover(state: dict[str, float | int], now: float) -> None:
        """Win back one slot per quiet interval while work is waiting.

        Counting completed items alone left a package of multi-gigabyte parts
        at half width for the rest of the download after a single failure.
        """
        if (int(state["concurrency"]) < int(state["ceiling"])
                and int(state["in_flight"]) >= int(state["concurrency"])
                and now >= float(state["cooldown_until"])
                and now - float(state["changed_at"]) >= RECOVERY_SECONDS):
            state["concurrency"] = int(state["concurrency"]) + 1
            state["changed_at"] = now

    def wake(self) -> None:
        """Let waiters notice that they were asked to stop."""
        with self._condition:
            self._condition.notify_all()

    def release(self, permit: AdaptivePermit) -> None:
        """Free a permit's slot and leave the host's record untouched."""
        with self._condition:
            state = self._states.get(permit.key)
            if not state:
                return
            state["in_flight"] = max(0, int(state["in_flight"]) - 1)
            self._global_in_flight = max(0, self._global_in_flight - 1)
            self._condition.notify_all()

    def finish(self, permit: AdaptivePermit, success: bool, *, status_code: int | None = None,
               retry_after: float | None = None, elapsed: float = 0.0) -> None:
        with self._condition:
            state = self._states.get(permit.key)
            if not state:
                return
            state["in_flight"] = max(0, int(state["in_flight"]) - 1)
            self._global_in_flight = max(0, self._global_in_flight - 1)
            if elapsed > 0:
                previous = float(state["ewma_latency"])
                state["ewma_latency"] = elapsed if not previous else previous * 0.8 + elapsed * 0.2
            if success:
                state["successes"] = int(state["successes"]) + 1
                state["failures"] = 0
                if int(state["successes"]) >= 5:
                    state["concurrency"] = min(int(state["ceiling"]), int(state["concurrency"]) + 1)
                    state["successes"] = 0
            else:
                state["failures"] = int(state["failures"]) + 1
                state["successes"] = 0
                state["concurrency"] = max(1, math.ceil(int(state["concurrency"]) / 2))
                state["changed_at"] = time.monotonic()
                retry = float(retry_after or 0)
                if retry <= 0:
                    retry = min(60.0, 2.0 ** min(int(state["failures"]) - 1, 5))
                state["cooldown_until"] = max(float(state["cooldown_until"]), time.monotonic() + retry + random.uniform(0.05, 0.25))
            self._condition.notify_all()

    def snapshot(self) -> list[dict[str, object]]:
        with self._condition:
            return [{"key": key, "concurrency": int(value["concurrency"]), "ceiling": int(value["ceiling"]),
                     "in_flight": int(value["in_flight"]), "failures": int(value["failures"]),
                     "cooldown_remaining": max(0.0, float(value["cooldown_until"]) - time.monotonic()),
                     "ewma_latency": round(float(value["ewma_latency"]), 4)} for key, value in sorted(self._states.items())]


class CircuitOpenError(RuntimeError):
    pass


class AdaptiveCircuitBreaker:
    """Per-host fail-fast circuit to avoid hammering a provider during outages."""

    def __init__(self, threshold: int = 3, cooldown: float = 30.0) -> None:
        self.threshold = max(1, threshold)
        self.cooldown = max(1.0, cooldown)
        self.failures = 0
        self.opened_until = 0.0
        self._lock = asyncio.Lock()

    async def before(self) -> None:
        async with self._lock:
            now = time.monotonic()
            if self.opened_until > now:
                raise CircuitOpenError("host circuit is open; retry is temporarily suppressed")
            if self.opened_until:
                self.opened_until = 0.0
                self.failures = 0

    async def record(self, success: bool) -> None:
        async with self._lock:
            if success:
                self.failures = 0
                self.opened_until = 0.0
            else:
                self.failures += 1
                if self.failures >= self.threshold:
                    self.opened_until = time.monotonic() + self.cooldown

    async def reset(self) -> None:
        async with self._lock:
            self.failures = 0
            self.opened_until = 0.0


@dataclass(slots=True)
class SchedulerPolicy:
    """Hard safety limits shared by every transfer backend."""

    max_active_tasks: int = 4
    max_active_segments: int = 16
    # The default UI setting permits eight connections per file. Keep the
    # host-wide safety cap aligned with that setting so segmented transfers do
    # not silently serialize behind a two-connection legacy default.
    per_host_transfers: int = 8
    per_host_requests_per_second: int = 8
    per_provider_transfers: int = 2
    per_account_transfers: int = 1
    # Segmented transfers may start conservatively and let the host window
    # grow. Backends can opt into a capability-appropriate initial width while
    # the existing bounded defaults remain unchanged.
    initial_segment_concurrency: int = 2
    provider_limits: dict[str, int] = field(default_factory=lambda: {
        "google-drive": 2,
        "1fichier": 1,
        "rapidgator": 1, "akirabox": 1,
        "ddownload": 1, "nitroflare": 1,
        "krakenfiles": 2,
        "pixeldrain": 2,
        "mega": 2,
        # DataNodes serves several parts of a package at once; a reference client
        # that reliably runs four concurrently caps nothing per provider. The 1
        # here silently serialized every multipart package regardless of what the
        # host ceiling had learned.
        "datanodes": 4,
        "fuckingfast": 1,
        "filekeeper": 1,
        "mediafire": 2,
        "terabox": 1,
    })
    max_segments_per_file: int = 8
    min_segment_size: int = 16 * 1024 * 1024
    max_file_size: int = 50 * 1024**3
    max_package_size: int = 200 * 1024**3
    min_free_space: int = 256 * 1024 * 1024
    bandwidth_bytes_per_second: int = 0
    max_retries: int = 4
    request_timeout_seconds: int = 30
    daily_byte_quota: int = 0
    archive_max_output_bytes: int = 500 * 1024**3
    archive_free_fraction: float = 0.8
    archive_max_file_count: int = 100_000
    archive_max_nesting_depth: int = 32
    archive_max_compression_ratio: float = 1000.0

    def to_dict(self) -> dict[str, object]:
        return {
            name: getattr(self, name) for name in (
                "max_active_tasks", "max_active_segments", "per_host_transfers",
                "per_host_requests_per_second", "per_provider_transfers", "per_account_transfers",
                "initial_segment_concurrency",
                "provider_limits", "max_segments_per_file", "min_segment_size", "max_file_size",
                "max_package_size", "min_free_space", "bandwidth_bytes_per_second", "max_retries",
                "request_timeout_seconds",
                "daily_byte_quota", "archive_max_output_bytes", "archive_free_fraction",
                "archive_max_file_count", "archive_max_nesting_depth", "archive_max_compression_ratio"
            )
        }


class AsyncTokenBucket:
    def __init__(self, rate: int = 0, capacity: int | None = None) -> None:
        self.rate = normalize_bandwidth_rate(rate)
        self.capacity = capacity or max(self.rate, 1024 * 1024)
        self.tokens = float(self.capacity)
        self.updated = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self, amount: int) -> None:
        if self.rate <= 0 or amount <= 0:
            return
        remaining = int(amount)
        while remaining > 0:
            async with self._lock:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
                self.updated = now
                take = min(remaining, self.capacity)
                if self.tokens >= take:
                    self.tokens -= take
                    remaining -= int(take)
                    continue
                wait = (take - self.tokens) / self.rate
            await asyncio.sleep(min(max(wait, 0.001), 1.0))

    async def set_rate(self, rate: int) -> None:
        async with self._lock:
            self.rate = normalize_bandwidth_rate(rate)
            self.capacity = max(self.rate, 1024 * 1024)
            self.tokens = min(self.tokens, float(self.capacity))
            self.updated = time.monotonic()


class AdaptiveHostWindow:
    """A bounded AIMD window for one host, gated by the host pressure breaker."""

    def __init__(
        self,
        ceiling: int,
        initial_window: int = 1,
        host: str = "",
        auditor: object = None,
    ) -> None:
        self.ceiling = max(1, ceiling)
        self.window = min(self.ceiling, max(1, int(initial_window)))
        self.in_flight = 0
        self.successes = 0
        self.host = (host or "").lower()
        self.circuit: AdaptiveCircuitBreaker | None = None
        self._auditor = auditor
        self._admission = AdmissionQueue()

    def _auditor_ref(self):
        if self._auditor is not None:
            return self._auditor
        from .concurrency_auditor import concurrency_auditor
        return concurrency_auditor

    def frozen_limit(self) -> int | None:
        """Breaker-enforced limit for this host, or None when the breaker is closed."""
        if not self.host:
            return None
        try:
            if self._auditor is None:
                from .host_control import host_control
                return host_control.admission_limit(self.host)
            return self._auditor_ref().breaker_admission_limit(self.host)
        except Exception as err:
            logger.warning("breaker admission lookup failed for %s: %s", self.host, err)
            return None

    def _width(self) -> int:
        """This host's throughput-driven width: Python's AIMD window, or Rust's
        (engine/host_control.py) when the engine runs in that mode."""
        if self._auditor is not None or not self.host:
            return self.window
        from .host_control import host_control
        return max(1, min(self.ceiling, host_control.window_width(self.host, self.window)))

    def effective_window(self) -> int:
        width = self._width()
        limit = self.frozen_limit()
        if limit is None:
            return width
        return max(1, min(width, limit))

    async def acquire(self) -> None:
        await self._admission.wait_for(lambda: self.in_flight < self.effective_window())
        self.in_flight += 1

    async def warm_start(self, initial_window: int) -> None:
        """Open a prepared segmented transfer at its configured width.

        A frozen breaker caps the window at its baseline; warming a host must
        never reopen past the freeze.
        """
        requested = min(self.ceiling, max(1, int(initial_window)))
        limit = self.frozen_limit()
        if limit is None:
            self.window = max(self.window, requested)
        else:
            self.window = max(1, min(requested, limit, self.effective_window()))
        self._admission.wake_head()

    async def release(
        self,
        success: bool | None,
        *,
        status_code: int | None = None,
        retry_after: float | None = None,
        throttle: bool = False,
        bytes_transferred: int = 0,
        seconds: float = 0.0,
    ) -> None:
        """Return a slot. `None` means the host had no part in the outcome.

        ``bytes_transferred`` and ``seconds`` describe the finished slot so the
        Rust width controller can judge whether the extra stream paid off.
        """
        active_width = self.in_flight
        self.in_flight = max(0, self.in_flight - 1)
        if success is None:
            self._admission.wake_head()
            return
        if success:
            self.successes += 1
            if self.successes >= max(2, self.window * 2):
                self.window = min(self.ceiling, self.window + 1)
                self.successes = 0
        else:
            self.window = max(1, (self.window + 1) // 2)
            self.successes = 0
        self._admission.wake_head()
        severe = throttle or status_code == 429 or bool(retry_after and retry_after > 0)
        if self._auditor is None and self.host:
            from .host_control import host_control
            host_control.window_sample(
                self.host, ok=bool(success), severe=severe, bytes_transferred=int(bytes_transferred or 0),
                seconds=float(seconds or 0.0), active_width=active_width, ceiling=self.ceiling,
            )
        if not success and severe:
            circuit = self.circuit
            if circuit is not None:
                await circuit.record(False)

    def snapshot(self) -> dict[str, object]:
        """Window/breaker state for telemetry consumers."""
        frozen = self.frozen_limit()
        return {
            "host": self.host,
            "ceiling": self.ceiling,
            "window": self.window,
            "effective_window": self.effective_window(),
            "frozen_limit": frozen,
            "in_flight": self.in_flight,
            "successes": self.successes,
        }


def item_admission_limit(static_limit: int, verified_ceiling: int | None,
                         breaker_limit: int | None, *,
                         learned_item_ceiling: int | None = None,
                         global_cap: int | None = None) -> int:
    """Combine optimistic capacity with authoritative pressure evidence.

    A historical success ceiling or self-tuned A/B ceiling may demonstrate more
    capacity than a static fallback.  It must not narrow the fallback: old runs
    may have observed only one stream because an upstream gate admitted only
    one.  Explicit breaker evidence (429/403/cooldown) is the sole narrowing
    input.
    """
    limit = max(1, int(static_limit))
    if verified_ceiling is not None:
        limit = max(limit, max(1, int(verified_ceiling)))
    if learned_item_ceiling is not None:
        limit = max(limit, max(1, int(learned_item_ceiling)))
    if global_cap is not None:
        limit = min(limit, max(1, int(global_cap)))
    if breaker_limit is not None:
        limit = min(limit, max(1, int(breaker_limit)))
    return limit


def _return_unclaimed_permit(waiting: "asyncio.Future[AdaptivePermit]") -> None:
    if waiting.cancelled():
        return
    error = waiting.exception()
    if error is None:
        waiting.result().abandon()
    elif not isinstance(error, AdmissionAborted):
        logger.warning("transfer admission failed after its task was cancelled: %s", error)


@dataclass(slots=True)
class ResourceManager:
    policy: SchedulerPolicy = field(default_factory=SchedulerPolicy)
    active_tasks: asyncio.Semaphore = field(init=False)
    active_segments: asyncio.Semaphore = field(init=False)
    bandwidth: AsyncTokenBucket = field(init=False)
    hosts: dict[str, AdaptiveHostWindow] = field(default_factory=dict)
    request_buckets: dict[str, AsyncTokenBucket] = field(default_factory=dict)
    circuits: dict[str, AdaptiveCircuitBreaker] = field(default_factory=dict)
    provider_slots: dict[str, ResizableSemaphore] = field(default_factory=dict)
    # Width each provider slot was built at. Without this the slot is created
    # once, at whatever limit happened to apply to the FIRST item, and can never
    # widen again -- so a provider whose host ceiling later rises stays pinned to
    # its opening width for the life of the process.
    provider_slot_widths: dict[str, int] = field(default_factory=dict)
    account_slots: dict[str, ResizableSemaphore] = field(default_factory=dict)
    # Provider manifest request rates pace resolver/API calls. Payloads usually
    # run against a separate CDN host and must not inherit that page-request
    # delay. Keep the public attribute for compatibility with diagnostics.
    provider_rates: dict[str, float] = field(default_factory=dict)
    bandwidth_scope: str = "global"
    _host_lock: asyncio.Lock = field(init=False, default_factory=asyncio.Lock)
    _provider_lock: asyncio.Lock = field(init=False, default_factory=asyncio.Lock)
    adaptive: AdaptiveTransferController = field(init=False)
    disk_ledger: "DiskReservationLedger" = field(init=False)

    def __post_init__(self) -> None:
        self.active_tasks = asyncio.Semaphore(self.policy.max_active_tasks)
        self.active_segments = asyncio.Semaphore(self.policy.max_active_segments)
        self.bandwidth = AsyncTokenBucket(self.policy.bandwidth_bytes_per_second)
        self.adaptive = AdaptiveTransferController(global_concurrency=self.policy.max_active_segments,
                                                   default_concurrency=max(1, self.policy.per_provider_transfers))
        self.disk_ledger = DiskReservationLedger()

    async def set_bandwidth_rate(self, rate: int) -> None:
        """Change the shared limiter without interrupting active transfers."""
        self.policy.bandwidth_bytes_per_second = normalize_bandwidth_rate(rate)
        self.bandwidth_scope = "global"
        await self.bandwidth.set_rate(self.policy.bandwidth_bytes_per_second)

    def bandwidth_diagnostics(self, scope: str | None = None) -> dict[str, object]:
        return {
            "rate_bytes_per_second": int(self.policy.bandwidth_bytes_per_second),
            "scope": scope or self.bandwidth_scope,
            "unlimited": self.policy.bandwidth_bytes_per_second == 0,
            "unit": "bytes_per_second",
        }

    def configure_provider(self, provider: str, *, concurrency: int | None = None,
                           requests_per_second: float | None = None) -> None:
        """Apply provider manifest concurrency and resolver request hints."""
        provider_id = str(provider).lower()
        if concurrency is not None:
            self.policy.provider_limits[provider_id] = max(1, int(concurrency))
        if requests_per_second is not None:
            self.provider_rates[provider_id] = max(0.0, float(requests_per_second))
        self.adaptive.configure(
            f"{provider_id}:global:unknown",
            ceiling=self.policy.provider_limits.get(provider_id, self.policy.per_provider_transfers),
            requests_per_second=self.provider_rates.get(provider_id, 0.0),
        )

    async def host_window(self, url: str) -> AdaptiveHostWindow:
        host = (urlsplit(url).hostname or "unknown").lower()
        async with self._host_lock:
            window = self.hosts.get(host)
            if window is None:
                window = AdaptiveHostWindow(self.policy.per_host_transfers, host=host)
                self.hosts[host] = window
            window.host = host
            window.circuit = self.circuits.setdefault(host, AdaptiveCircuitBreaker())
            return window

    async def prepare_segment_window(self, url: str, width: int) -> AdaptiveHostWindow:
        """Warm the shared host cap once before launching segmented workers."""
        host = (urlsplit(url).hostname or "unknown").lower()
        async with self._host_lock:
            window = self.hosts.get(host)
            if window is None:
                window = AdaptiveHostWindow(self.policy.per_host_transfers, host=host)
                self.hosts[host] = window
            window.host = host
            window.circuit = self.circuits.setdefault(host, AdaptiveCircuitBreaker())
            await window.warm_start(width)
            return window

    def host_snapshots(self) -> list[dict[str, object]]:
        """Aggregate window/breaker snapshots for diagnostics and telemetry."""
        return [window.snapshot() for window in self.hosts.values()]

    async def acquire_request(self, url: str) -> None:
        host = (urlsplit(url).hostname or "unknown").lower()
        async with self._host_lock:
            bucket = self.request_buckets.setdefault(
                host,
                AsyncTokenBucket(self.policy.per_host_requests_per_second, self.policy.per_host_requests_per_second),
            )
        await bucket.acquire(1)

    async def circuit_for(self, url: str) -> AdaptiveCircuitBreaker:
        host = (urlsplit(url).hostname or "unknown").lower()
        async with self._host_lock:
            return self.circuits.setdefault(host, AdaptiveCircuitBreaker())

    async def reset_circuits(self) -> None:
        async with self._host_lock:
            for circuit in self.circuits.values():
                await circuit.reset()

    def provider_slot_waiters(self, provider: str) -> int:
        slot = self.provider_slots.get(str(provider or "").lower())
        return slot.waiters if slot is not None else 0

    def resize_item_slot(self, provider: str, target_width: int) -> None:
        """Resize a provider item gate (shrink or grow) without stranding holders."""
        pid = str(provider or "").lower()
        if not pid:
            return
        width = max(1, int(target_width))
        slot = self.provider_slots.get(pid)
        if slot is not None:
            slot.resize(width)
            self.provider_slot_widths[pid] = width
        prefix = f"{pid}:"
        for key, account in self.account_slots.items():
            if key.startswith(prefix):
                account.resize(self._account_width(pid, width))
        with self.adaptive._condition:
            changed = False
            for key, state in self.adaptive._states.items():
                if key.startswith(prefix):
                    if int(state["ceiling"]) != width:
                        state["ceiling"] = width
                        state["concurrency"] = width if width > int(state["concurrency"]) else min(int(state["concurrency"]), width)
                        changed = True
            if changed:
                self.adaptive._condition.notify_all()

    def _account_width(self, provider: str, width: int) -> int:
        """A signed-in account gets what its provider states, or the cautious default if it states nothing.

        A fixed 1 here held every second MEGA file back for as long as the first one ran.
        """
        floor = max(1, int(self.policy.per_account_transfers))
        return max(floor, width) if provider in self.policy.provider_limits else floor

    @asynccontextmanager
    async def item_slot(self, item):
        """Reserve provider/account capacity for the whole resolved item."""
        provider = str(getattr(item, "provider", "unknown") or "unknown").lower()
        target_host = (urlsplit(getattr(item, "direct_url", "") or getattr(item, "source_url", "")).hostname or "").lower()

        static_limit = self.policy.provider_limits.get(provider, self.policy.per_provider_transfers)
        if target_host:
            from .host_control import host_control
            global_cap = max(static_limit, int(self.policy.max_active_tasks))
            limit = host_control.item_admission_width(target_host, static_limit, global_cap=global_cap)
        else:
            limit = item_admission_limit(static_limit, None, None)
        async with self._provider_lock:
            width = max(1, limit)
            provider_slot = self.provider_slots.get(provider)
            if provider_slot is None:
                provider_slot = ResizableSemaphore(width)
                self.provider_slots[provider] = provider_slot
                self.provider_slot_widths[provider] = width
            else:
                # Grow only on entry so an unknown-host sibling cannot shrink
                # an established slot; explicit reverts/pressure use resize_item_slot.
                opened_at = self.provider_slot_widths.get(provider, width)
                if width > opened_at:
                    provider_slot.resize(width)
                    self.provider_slot_widths[provider] = width
            account_ref = (getattr(item, "metadata", {}) or {}).get("account_ref")
            account_key = f"{provider}:{account_ref}" if account_ref else None
            account_slot = None
            if account_key:
                account_width = self._account_width(provider, self.provider_slot_widths[provider])
                account_slot = self.account_slots.get(account_key)
                if account_slot is None:
                    account_slot = self.account_slots[account_key] = ResizableSemaphore(account_width)
                else:
                    account_slot.resize(account_width)
        key = f"{provider}:{account_ref or '-'}:{target_host or 'unknown'}"
        permit = await self._acquire_permit(
            key,
            ceiling=limit,
            # Resolver/API pacing belongs to PluginRegistry.acquire(). Reusing
            # it here spaced DataNodes CDN payload starts two seconds apart even
            # after all four files had already resolved.
            requests_per_second=0.0,
            # A provider/storage limit is already an admission decision. Starting
            # another controller below it silently serializes large packages for
            # several complete files before AIMD can learn the same width.
            initial_concurrency=limit,
        )
        provider_acquired = False
        account_acquired = False
        try:
            await provider_slot.acquire()
            provider_acquired = True
            if account_slot is not None:
                await account_slot.acquire()
                account_acquired = True
            yield
            permit.settle(None)
        except BaseException as exc:
            permit.settle(exc)
            raise
        finally:
            if account_acquired and account_slot is not None:
                await account_slot.release()
            if provider_acquired:
                await provider_slot.release()

    async def _acquire_permit(self, key: str, **options) -> AdaptivePermit:
        """Wait for an adaptive permit; cancelling the wait cannot strand one.

        The wait runs on a thread that outlives its cancelled awaiter, so a
        permit granted after the cancellation has to be handed straight back.
        """
        if (
            isinstance(self.adaptive, AdaptiveTransferController)
            and getattr(self.adaptive.acquire, "__func__", None) is AdaptiveTransferController.acquire
        ):
            fast = self.adaptive.try_acquire(key, **options)
            if fast is not None:
                return fast
        abort = threading.Event()
        waiting = asyncio.ensure_future(
            asyncio.to_thread(self.adaptive.acquire, key, abort=abort, **options))
        try:
            # asyncio.wait leaves the thread running when this task is cancelled.
            await asyncio.wait([waiting])
        except asyncio.CancelledError:
            abort.set()
            self.adaptive.wake()
            waiting.add_done_callback(_return_unclaimed_permit)
            raise
        return waiting.result()


def _volume_root_key(path: object) -> str:
    """Canonical drive/mount key so sibling downloads share one reservation bucket."""
    import os
    raw = os.path.abspath(str(path))
    if os.name == "nt":
        drive, _ = os.path.splitdrive(raw)
        return (drive or raw[:2]).upper() + "\\"
    best = "/"
    cur = raw
    while cur and cur != os.path.dirname(cur):
        if os.path.ismount(cur):
            best = cur
            break
        cur = os.path.dirname(cur)
    return best


class DiskReservationLedger:
    """Tracks promised remaining bytes and active destination files across tasks."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[str, int]] = {}
        self._destinations: dict[str, str] = {}
        self._task_destinations: dict[str, set[str]] = {}

    @staticmethod
    def _destination_key(dest_path: object) -> str:
        import os
        return os.path.normcase(os.path.realpath(str(dest_path)))

    def claim_destination(self, task_id: str, dest_path: object) -> str | None:
        """Claim an active destination path for ``task_id``.

        Returns ``None`` on success, or the owning ``task_id`` when a different
        active task is already writing to that exact path (prevents two mirrors
        from clobbering the same ``.part`` file and raising ``os error 2``).
        """
        key = self._destination_key(dest_path)
        with self._lock:
            owner = self._destinations.get(key)
            if owner is not None and owner != task_id:
                return owner
            self._destinations[key] = task_id
            self._task_destinations.setdefault(task_id, set()).add(key)
            return None

    def release_destination(self, task_id: str) -> None:
        with self._lock:
            for key in self._task_destinations.pop(task_id, ()):
                if self._destinations.get(key) == task_id:
                    self._destinations.pop(key, None)

    def reserve(
        self,
        task_id: str,
        dest_path: object,
        free_bytes: int,
        required_bytes: int,
        margin_bytes: int,
    ) -> tuple[bool, int]:
        """Atomically check and record a task's remaining byte reservation.

        Returns ``(allowed, other_reserved_bytes)``. Zero-byte / unknown-size
        requests never reserve or block known-size siblings.
        """
        needed = max(0, int(required_bytes))
        margin = max(0, int(margin_bytes))
        key = _volume_root_key(dest_path)
        with self._lock:
            other_reserved = sum(
                rem for tid, (vkey, rem) in self._entries.items()
                if tid != task_id and vkey == key
            )
            if needed > 0 and free_bytes < needed + other_reserved + margin:
                return False, other_reserved
            if needed > 0:
                self._entries[task_id] = (key, needed)
            else:
                self._entries.pop(task_id, None)
            return True, other_reserved

    def update_written(self, task_id: str, total_bytes: int, written_bytes: int) -> None:
        rem = max(0, int(total_bytes) - max(0, int(written_bytes)))
        with self._lock:
            entry = self._entries.get(task_id)
            if entry is None:
                return
            if rem == 0:
                self._entries.pop(task_id, None)
            else:
                self._entries[task_id] = (entry[0], rem)

    def release(self, task_id: str) -> None:
        with self._lock:
            self._entries.pop(task_id, None)
            for key in self._task_destinations.pop(task_id, ()):
                if self._destinations.get(key) == task_id:
                    self._destinations.pop(key, None)

    def reserved_for(self, dest_path: object, exclude_task_id: str | None = None) -> int:
        key = _volume_root_key(dest_path)
        with self._lock:
            return sum(
                rem for tid, (vkey, rem) in self._entries.items()
                if tid != exclude_task_id and vkey == key
            )

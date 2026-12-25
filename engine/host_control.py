"""Which breaker decides whether a host is cooling down: Python, Rust, or both.

Step 1 of moving scheduling into Rust ``transfer-core``. Every host-cooldown
check and every pressure/success signal goes through here, so the Rust breaker
sees exactly what the Python ``HostPressureBreaker`` sees.

Modes (``general.hostControl`` setting):

* ``python`` -- the Python breaker decides; Rust is not called.
* ``shadow`` -- the Python breaker decides; Rust is fed the same signals and any
  disagreement is logged as ``[HOST_CONTROL_DIVERGENCE]`` (diagnostic override).
* ``rust``   -- the Rust breaker decides (default); the Python breaker is still
  fed for fallback whenever ``transfer-core`` cannot answer.

Rust breaker state lives in the ``transfer-core`` process and is not persisted;
a restart of that process starts every host closed (logged as
``[HOST_CONTROL_RUST_RESTARTED]``).
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Optional

from .concurrency_auditor import BREAKER_FROZEN, CooldownStatus, concurrency_auditor
from .telemetry import telemetry_bus

MODES = ("python", "shadow", "rust")
DEFAULT_MODE = "rust"
_LOOPBACK = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}
_STATUS_TTL_SECONDS = 0.25
_RPC_TIMEOUT_SECONDS = 0.5
_UNAVAILABLE_RETRY_SECONDS = 30.0
# Widths move on every completion, so their disagreements are summarised at most
# once a minute per host instead of on every change.
_WIDTH_DIVERGENCE_INTERVAL_SECONDS = 60.0


def json_safe(value: dict[str, Any]) -> tuple:
    """A hashable, order-stable form of a decision for divergence tracking."""
    return tuple(sorted((k, tuple(v) if isinstance(v, list) else v) for k, v in value.items()))


def _record(level: str, message: str, context: dict[str, Any]) -> None:
    telemetry_bus.record(level=level, subsystem="engine:host_control", message=message, context=context, tier="engine")


class HostControl:
    def __init__(self, request: Optional[Callable[[str, dict[str, Any]], tuple[Any, int]]] = None) -> None:
        self._request = request
        self._mode_getter: Callable[[], str] = lambda: DEFAULT_MODE
        self._lock = threading.Lock()
        self._status: dict[str, dict[str, Any]] = {}
        self._status_at = 0.0
        self._generation: Optional[int] = None
        self._unavailable_until = 0.0
        self._divergence: dict[tuple[str, str], tuple[Any, Any]] = {}
        self._divergence_logged_at: dict[tuple[str, str], float] = {}
        self._item_width_cache: dict[str, int] = {}
        self._item_pressure_delta: dict[str, int] = {}
        self._item_retry_delta: dict[str, int] = {}
        self._needs_item_hydration = False
        # Widths Python was using while Rust had no samples: Rust starts from them.
        self._seed_widths: dict[str, int] = {}

    # -- configuration -------------------------------------------------------

    def configure(self, mode_getter: Callable[[], str]) -> None:
        self._mode_getter = mode_getter

    def mode(self) -> str:
        try:
            mode = str(self._mode_getter() or DEFAULT_MODE).lower()
        except Exception as exc:  # settings unreadable: say so and keep the safe default
            _record("WARNING", f"[HOST_CONTROL_MODE_UNREADABLE] {exc}", {"error": str(exc), "mode": DEFAULT_MODE})
            return DEFAULT_MODE
        return mode if mode in MODES else DEFAULT_MODE

    # -- Rust transport ------------------------------------------------------

    def _rpc(self, method: str, params: dict[str, Any]) -> Optional[dict[str, Any]]:
        if time.monotonic() < self._unavailable_until:
            return None
        try:
            if self._request is not None:
                result, generation = self._request(method, params)
            else:
                from .rust_session import session
                sess = session()
                if not sess.available():
                    raise RuntimeError("transfer-core binary not found")
                result, generation = sess.request(method, params, timeout=_RPC_TIMEOUT_SECONDS)
        except Exception as exc:
            self._unavailable_until = time.monotonic() + _UNAVAILABLE_RETRY_SECONDS
            _record("WARNING", f"[HOST_CONTROL_RUST_UNAVAILABLE] {method}: {exc}; using the Python breaker for "
                    f"{int(_UNAVAILABLE_RETRY_SECONDS)}s", {"method": method, "error": str(exc)})
            return None
        if self._generation is not None and generation != self._generation:
            _record("WARNING", "[HOST_CONTROL_RUST_RESTARTED] transfer-core restarted; Rust breakers start closed",
                    {"previous_generation": self._generation, "generation": generation})
            with self._lock:
                self._status = {}
                self._status_at = 0.0
                self._item_width_cache = {}
                self._needs_item_hydration = True
            self._generation = generation
            self._restore_cooldowns()
        self._generation = generation
        return result if isinstance(result, dict) else None

    def _restore_cooldowns(self) -> None:
        """Tell a restarted core which hosts still asked us to wait; it starts with none."""
        now, restored = time.time(), []
        for prof in concurrency_auditor.list_profiles():
            remaining = float(prof.breaker.cooldown_until or 0.0) - now
            if prof.breaker.state != BREAKER_FROZEN or remaining <= 0 or not prof.host or prof.host in _LOOPBACK:
                continue
            self._signal(prof.host, "data", False, pressure=True, retry_after=remaining)
            restored.append(prof.host)
        if restored:
            _record("INFO", f"[HOST_CONTROL_COOLDOWNS_RESTORED] {len(restored)} host(s) still cooling down",
                    {"hosts": restored[:20]})

    def _rust_status(self, host: str) -> Optional[dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            fresh = now - self._status_at < _STATUS_TTL_SECONDS
            if fresh:
                return self._status.get(host, {})
        snapshot = self._rpc("orchestrator_host_status", {})
        if snapshot is None:
            return None
        by_host: dict[str, dict[str, Any]] = {}
        for entry in snapshot.get("hosts") or []:
            name = str(entry.get("host") or "")
            prior = by_host.get(name)
            # Several routes per host: the longest cooldown wins.
            if prior is None or int(entry.get("remaining_ms") or 0) > int(prior.get("remaining_ms") or 0):
                by_host[name] = entry
        with self._lock:
            self._status, self._status_at = by_host, time.monotonic()
        return by_host.get(host, {})

    def _signal(self, host: str, stage: str, ok: bool, *, pressure: bool = False, retry_after: float = 0.0,
                progress: bool = False) -> None:
        if self.mode() == "python" or not host or host in _LOOPBACK:
            return
        params: dict[str, Any] = {"host": host, "stage": stage, "ok": ok, "pressure": pressure}
        if progress:
            params["progress"] = True
        if retry_after > 0:
            params["retry_after_s"] = float(retry_after)
        if self._rpc("orchestrator_host_signal", params) is not None:
            with self._lock:
                self._status_at = 0.0  # next check sees this signal

    # -- decisions -----------------------------------------------------------

    def cooldown(self, host: str) -> CooldownStatus:
        """Step 1: is the host cooling down (no new downloads start on it)?"""
        clean = (host or "").lower().strip()
        mode = self.mode()
        if mode == "python" or not clean or clean in _LOOPBACK:
            return concurrency_auditor.is_host_in_cooldown(clean)
        rust = self._rust_status(clean)
        if rust is None:
            return concurrency_auditor.is_host_in_cooldown(clean)
        remaining = int(rust.get("remaining_ms") or 0) / 1000.0
        rust_cd = bool(rust.get("cooling_down"))
        rust_status = CooldownStatus(rust_cd, remaining, f"Rust host breaker open ({int(remaining)}s remaining)" if rust_cd else "")
        if mode == "rust":
            return rust_status
        python = concurrency_auditor.is_host_in_cooldown(clean)
        label = lambda cd: "cooling" if cd else "open"  # noqa: E731
        self._note_divergence("cooldown", clean, mode, bool(python), rust_cd, label, {
            "python_remaining": round(python[1], 1), "python_reason": python[2],
            "rust_remaining": round(remaining, 1),
        })
        return python

    def admission_limit(self, host: str) -> Optional[int]:
        """Step 2: the breaker's cap on parallel downloads for a host, or None when it is healthy.

        Python caps at its pre-trip baseline while frozen and at a probe width
        while recovering. Rust allows one stream while its breaker is open or
        probing (a single canary) and no cap once closed.
        """
        clean = (host or "").lower().strip()
        if not clean:
            return None
        mode = self.mode()
        if mode == "python" or clean in _LOOPBACK:
            return concurrency_auditor.breaker_admission_limit(clean)
        rust_entry = self._rust_status(clean)
        if rust_entry is None:
            return concurrency_auditor.breaker_admission_limit(clean)
        probing = rust_entry.get("ctrl_state") in ("open", "half_open") or rust_entry.get("data_state") in ("open", "half_open")
        rust = 1 if (rust_entry.get("cooling_down") or probing) else None
        if mode == "rust":
            return rust
        python = concurrency_auditor.breaker_admission_limit(clean)
        label = lambda cap: "no cap" if cap is None else f"cap {cap}"  # noqa: E731
        self._note_divergence("limit", clean, mode, python, rust, label, {
            "rust_ctrl_state": rust_entry.get("ctrl_state"), "rust_data_state": rust_entry.get("data_state"),
        })
        return python

    def window_width(self, host: str, python_window: int) -> int:
        """Step 3: how many transfers a healthy host gets, from throughput feedback.

        Python grows its AIMD window by one after ``2 x window`` clean releases and
        halves it on a failure. Rust's controller trims on rising time-to-first-byte
        and only grows when the extra stream raised total throughput by > 6%.
        """
        clean = (host or "").lower().strip()
        mode = self.mode()
        if mode == "python" or not clean or clean in _LOOPBACK:
            return python_window
        entry = self._rust_status(clean)
        rust = int((entry or {}).get("data_width") or 0)
        if not rust:  # Rust has no samples for this host yet: no opinion
            self._seed_widths.setdefault(clean, max(1, int(python_window)))
            return python_window
        if mode == "rust":
            return rust
        self._note_divergence("width", clean, mode, python_window, rust, str, {},
                              min_interval=_WIDTH_DIVERGENCE_INTERVAL_SECONDS)
        return python_window

    def storage_limit(self, host: str, python_limit: int) -> int:
        """Step 5: parallel streams for a storage server, before the breaker cap.

        Python keeps a stored per-server limit (``hosters.json``) plus a temporary
        probe allowance when work is queued. Rust uses the same throughput-driven
        width as step 3 for that server, so in ``rust`` mode both questions get
        one answer.
        """
        clean = (host or "").lower().strip()
        mode = self.mode()
        if mode == "python" or not clean or clean in _LOOPBACK:
            return python_limit
        entry = self._rust_status(clean)
        rust = int((entry or {}).get("data_width") or 0)
        if not rust:  # Rust has no samples for this server yet: no opinion
            self._seed_widths[clean] = max(1, int(python_limit))
            return python_limit
        if mode == "rust":
            return rust
        self._note_divergence("storage", clean, mode, python_limit, rust, str, {},
                              min_interval=_WIDTH_DIVERGENCE_INTERVAL_SECONDS)
        return python_limit

    def _package_gate(self, kind: str, key: str, python_fn: Callable[[], Any], params: dict[str, Any], from_rust: Callable[[dict], Any]) -> Any:
        """Shared step-6 plumbing: ask Rust the same question, compare or use its answer."""
        mode = self.mode()
        if mode == "python":
            return python_fn()
        result = self._rpc("orchestrator_package_gate", params)
        if result is None:
            return python_fn()
        rust = from_rust(result)
        if mode == "rust":
            return rust
        python = python_fn()
        # Package decisions are rare (one per part per tick at most): log every new disagreement.
        self._note_divergence(kind, key, mode, json_safe(python.as_dict()), json_safe(rust.as_dict()),
                              lambda d: str(d), {})
        return python

    def package_siblings(self, package_key: str, members: list[Any], part1_id: str, *, part1_proven: bool,
                         since_last_release: float, stagger: float, leader_settled: bool = False,
                         max_lanes: int | None = None) -> Any:
        """Step 6a: which later parts wait behind part 1, and which one to release now."""
        from .multipart_gate import SiblingDecision, sibling_decision
        params: dict[str, Any] = {
            "action": "siblings", "part1_id": part1_id, "part1_proven": part1_proven,
            "since_last_release_s": min(since_last_release, 1e9), "stagger_s": stagger,
            "leader_settled": leader_settled,
            "members": [{"id": m.id, "part": m.part, "state": m.state} for m in members],
        }
        if max_lanes is not None:
            params["max_lanes"] = int(max_lanes)
        return self._package_gate(
            "siblings", package_key,
            lambda: sibling_decision(members, part1_id, part1_proven=part1_proven,
                                     since_last_release=since_last_release, stagger=stagger,
                                     leader_settled=leader_settled, max_lanes=max_lanes),
            params,
            lambda r: SiblingDecision(
                part1_released=bool(r.get("part1_released")), hold=list(r.get("hold") or []),
                release=r.get("release"), active_lanes=int(r.get("active_lanes") or 0),
                max_lanes=int(r.get("max_lanes") or 0)),
        )

    def package_payload(self, package_key: str, task_id: str, members: list[Any], *, timed_out: bool) -> Any:
        """Step 6b: whether a resolved DataNodes part may start its payload now."""
        from .multipart_gate import PayloadDecision, payload_decision
        params = {"action": "payload", "task_id": task_id, "timed_out": timed_out,
                  "members": [{"id": m.id, "part": m.part, "state": m.state} for m in members]}
        return self._package_gate(
            "payload", f"{package_key}:{task_id}",
            lambda: payload_decision(task_id, members, timed_out=timed_out),
            params,
            lambda r: PayloadDecision(
                release=bool(r.get("release")), reason=str(r.get("reason") or ""), pending=list(r.get("pending") or [])),
        )

    def window_sample(self, host: str, *, ok: bool, severe: bool, bytes_transferred: int, seconds: float,
                      active_width: int, ceiling: int) -> None:
        """Feed one finished transfer slot to the Rust width controller."""
        clean = (host or "").lower().strip()
        if self.mode() == "python" or not clean or clean in _LOOPBACK:
            return
        params: dict[str, Any] = {
            "host": clean, "ok": bool(ok), "severe": bool(severe),
            "active_width": max(1, int(active_width)), "ceiling": max(1, int(ceiling)),
        }
        seed = self._seed_widths.get(clean)
        if seed:
            params["seed_width"] = seed
        if ok and bytes_transferred > 0 and seconds > 0:
            # Throughput of this slot times the slots in use approximates the host total.
            params["goodput_bps"] = bytes_transferred / seconds * params["active_width"]
        self._rpc("orchestrator_host_width_sample", params)

    def resolve_pace(self, host: str, python_wait: float) -> float:
        """Step 4: seconds to wait before the next link-grab on ``host``.

        Python spaces grabs by a minimum gap since the last one
        (``ResolveStaggerController``). Rust uses a GCRA pacer (burst of 2,
        Retry-After honoured). In ``rust`` mode a zero return means the grab
        is already reserved, so call again after waiting until it returns 0.
        """
        clean = (host or "").lower().strip()
        mode = self.mode()
        if mode == "python" or not clean or clean in _LOOPBACK:
            return python_wait
        result = self._rpc("orchestrator_host_pace", {"host": clean, "action": "reserve" if mode == "rust" else "peek"})
        if result is None:
            return python_wait
        rust_wait = int(result.get("wait_ms") or 0) / 1000.0
        if mode == "rust":
            return rust_wait
        # Compare in half-second steps: sub-second scheduling noise is not a disagreement.
        self._note_divergence("pace", clean, mode, round(python_wait * 2) / 2, round(rust_wait * 2) / 2,
                              lambda s: f"wait {s:.1f}s", {}, min_interval=_WIDTH_DIVERGENCE_INTERVAL_SECONDS)
        return python_wait

    def resolve_started(self, host: str) -> None:
        """A link-grab began; in ``shadow`` mode Rust's clock records it so its pacing stays comparable."""
        clean = (host or "").lower().strip()
        if self.mode() == "shadow" and clean and clean not in _LOOPBACK:
            self._rpc("orchestrator_host_pace", {"host": clean, "action": "record"})

    def resolve_rejected(self, host: str, *, status_code: Optional[int] = None, reason: str = "",
                         retry_after: float = 0.0) -> None:
        """A site rejected a link-grab; widen Rust's spacing for the same rejections Python reacts to."""
        from .resolve_stagger import ResolveStaggerController
        clean = (host or "").lower().strip()
        kind = ResolveStaggerController.classify_rejection(status_code, reason)
        if kind is None or self.mode() == "python" or not clean or clean in _LOOPBACK:
            return
        params: dict[str, Any] = {"host": clean, "action": "rejection", "kind": kind}
        if retry_after > 0:
            params["retry_after_s"] = float(retry_after)
        self._rpc("orchestrator_host_pace", params)

    def _note_divergence(self, kind: str, host: str, mode: str, python: Any, rust: Any,
                         label: Callable[[Any], str], context: dict[str, Any], *,
                         min_interval: float = 0.0) -> None:
        """Log a disagreement once, when it starts or changes, not on every check."""
        pair = (python, rust)
        now = time.monotonic()
        with self._lock:
            previous = self._divergence.get((kind, host))
            self._divergence[(kind, host)] = pair
            if python != rust and previous != pair and min_interval:
                if now - self._divergence_logged_at.get((kind, host), -min_interval) < min_interval:
                    return
                self._divergence_logged_at[(kind, host)] = now
        if python == rust or previous == pair:
            return
        decider = "rust" if mode == "rust" else "python"
        _record("INFO", f"[HOST_CONTROL_DIVERGENCE] {kind} {host}: python={label(python)} rust={label(rust)} "
                f"({mode} mode, {decider} decides)",
                {"kind": kind, "host": host, "mode": mode, "python": python, "rust": rust, **context})

    # -- signals (the Python breaker is always fed) ----------------------------

    def hydrate_item_ceilings(self, *, now_ms: Optional[int] = None) -> int:
        """Push persisted learned item ceilings and cooldowns into Rust after startup or restart."""
        if self.mode() == "python":
            return 0
        now_wall = int(time.time() * 1000) if now_ms is None else int(now_ms)
        hydrated = 0
        with self._lock:
            self._needs_item_hydration = False
        for prof in concurrency_auditor.list_profiles():
            if not prof.host or prof.host in _LOOPBACK:
                continue
            has_ceil = prof.learned_item_ceiling is not None and prof.learned_item_ceiling >= 1
            cd_ms = int(prof.item_probe_cooldown_until * 1000) if prof.item_probe_cooldown_until else 0
            if not has_ceil and cd_ms <= now_wall:
                continue
            params: dict[str, Any] = {
                "host": prof.host,
                "learned_set_at_ms": int(prof.learned_item_set_at * 1000) if prof.learned_item_set_at else 0,
                "cooldown_until_ms": cd_ms,
                "now_ms": now_wall,
            }
            if has_ceil:
                params["learned_ceiling"] = int(prof.learned_item_ceiling or 0)
            if self._rpc("orchestrator_hydrate_item_ceiling", params) is not None:
                hydrated += 1
        return hydrated

    def note_item_pressure(self, host: str) -> None:
        clean = (host or "").lower().strip()
        if clean:
            with self._lock:
                self._item_pressure_delta[clean] = self._item_pressure_delta.get(clean, 0) + 1

    def note_item_retry(self, host: str) -> None:
        clean = (host or "").lower().strip()
        if clean:
            with self._lock:
                self._item_retry_delta[clean] = self._item_retry_delta.get(clean, 0) + 1

    def pop_item_deltas(self, host: str) -> tuple[int, int]:
        clean = (host or "").lower().strip()
        with self._lock:
            return self._item_pressure_delta.pop(clean, 0), self._item_retry_delta.pop(clean, 0)

    def item_admission_width(self, host: str, static_limit: int, *, global_cap: int = 8) -> int:
        """Authoritative item concurrency for a host (breaker always clamps to 1)."""
        from .limits import item_admission_limit
        clean = (host or "").lower().strip()
        cap = max(1, int(global_cap))
        base = max(1, int(static_limit))
        if not clean:
            return min(base, cap)
        breaker_limit = self.admission_limit(clean)
        prof = concurrency_auditor.get_profile(clean)
        now = time.time()
        learned = prof.learned_item_ceiling
        if learned is not None and (now - float(prof.learned_item_set_at or 0.0)) >= 24 * 60 * 60.0:
            learned = None
        if self.mode() == "rust" and clean not in _LOOPBACK:
            with self._lock:
                cached = self._item_width_cache.get(clean)
            if cached is not None:
                if breaker_limit is not None:
                    return max(1, min(cached, int(breaker_limit), cap))
                return max(1, min(cached, cap))
        return item_admission_limit(
            base,
            prof.verified_ceiling,
            breaker_limit,
            learned_item_ceiling=learned,
            global_cap=cap,
        )

    def item_width_tick(
        self,
        host: str,
        *,
        base_floor: int,
        global_cap: int,
        active_items: int,
        waiting_items: int,
        aggregate_goodput_bps: float,
        dead_streams: int = 0,
        pressure_delta: int = 0,
        retries_delta: int = 0,
        route_id: str = "direct",
        now_ms: Optional[int] = None,
    ) -> int:
        """Advance the Rust self-tuning A/B item-concurrency prober and persist updates."""
        clean = (host or "").lower().strip()
        cap = max(1, int(global_cap))
        base = max(1, min(int(base_floor), cap))
        if not clean or clean in _LOOPBACK or self.mode() == "python":
            return self.item_admission_width(clean, base, global_cap=cap)
        if self._needs_item_hydration:
            self.hydrate_item_ceilings(now_ms=now_ms)
        params: dict[str, Any] = {
            "host": clean,
            "route_id": route_id or "direct",
            "base_floor": base,
            "global_cap": cap,
            "active_items": max(0, int(active_items)),
            "waiting_items": max(0, int(waiting_items)),
            "aggregate_goodput_bps": max(0.0, float(aggregate_goodput_bps)),
            "dead_streams": max(0, int(dead_streams)),
            "pressure_delta": max(0, int(pressure_delta)),
            "retries_delta": max(0, int(retries_delta)),
        }
        if now_ms is not None:
            params["now_ms"] = int(now_ms)
        res = self._rpc("orchestrator_item_width_tick", params)
        if res is None:
            return self.item_admission_width(clean, base, global_cap=cap)
        width = max(1, min(int(res.get("width") or base), cap))
        with self._lock:
            self._item_width_cache[clean] = width
        if res.get("persist"):
            raw_ceil = res.get("learned_ceiling")
            set_at = float(res.get("learned_set_at_ms") or 0) / 1000.0
            cd_until = float(res.get("cooldown_until_ms") or 0) / 1000.0
            concurrency_auditor.record_learned_item_ceiling(
                clean, int(raw_ceil) if raw_ceil else None, set_at, cooldown_until=cd_until,
            )
        event = res.get("event")
        if event:
            _record("INFO", f"[ITEM_WIDTH_PROBE] {clean}: {event} (width={width}, state={res.get('state')})", {
                "host": clean,
                "event": event,
                "width": width,
                "state": res.get("state"),
                "gain_ratio": res.get("gain_ratio"),
                "learned_ceiling": res.get("learned_ceiling"),
                "waiting_items": waiting_items,
                "active_items": active_items,
            })
        return width

    def breaker_snapshot(self, host: str) -> dict[str, Any]:
        """Structured breaker snapshot routed through host_control."""
        clean = (host or "").lower().strip()
        snap = dict(concurrency_auditor.breaker_snapshot(clean))
        if self.mode() == "rust" and clean and clean not in _LOOPBACK:
            cd = self.cooldown(clean)
            if cd.in_cooldown:
                snap["cooldown_remaining"] = max(float(snap.get("cooldown_remaining") or 0.0), float(cd.remaining_seconds))
                snap["state"] = "open"
        return snap

    def admission_decision(self, host: str, task_id: str | None = None, active: int | None = None,
                           max_global: int = 100) -> tuple[bool, int, str]:
        """Authoritative per-host admission gate honoring Rust cooldowns."""
        clean = (host or "").lower().strip()
        if self.mode() == "rust" and clean and clean not in _LOOPBACK:
            cd = self.cooldown(clean)
            if cd.in_cooldown:
                return False, 1, cd.reason
        return concurrency_auditor.admission_decision(clean, task_id=task_id, active=active, max_global=max_global)

    def record_stream_denied(self, host: str, failing_task_id: str, *, status_code: Optional[int] = None,
                             response_text: str = "", cooldown_seconds: float = 300.0) -> int:
        clean = (host or "").lower().strip()
        self.note_item_pressure(clean)
        result = concurrency_auditor.record_stream_denied(
            clean, failing_task_id, status_code=status_code,
            response_text=response_text, cooldown_seconds=cooldown_seconds,
        )
        if clean:
            # Our own estimate, not a wait the host asked for.
            self._signal(clean, "data", False, pressure=True, retry_after=min(cooldown_seconds, 90.0))
        return result

    def pressure_failure(self, host: str, task_id: str = "", *, stage: str, status_code: Optional[int] = None,
                         retry_after: float = 0.0, response_text: str = "", error_text: str = "",
                         partial_chunks: int = 0) -> Optional[str]:
        reason = concurrency_auditor.note_pressure_failure(
            host, task_id, status_code=status_code, retry_after=retry_after,
            response_text=response_text, error_text=error_text, partial_chunks=partial_chunks,
        )
        # Rust sees the same classification as Python: only a confirmed host-pressure
        # reason is a host signal (it trips at once). A broken link or a rejected
        # CAPTCHA token says nothing about the host and is not counted against it.
        if reason is not None:
            self.note_item_pressure(host)
            self._signal((host or "").lower(), stage, False, pressure=True, retry_after=retry_after)
        return reason

    def resolve_success(self, host: str, task_id: str = "") -> bool:
        recovered = concurrency_auditor.record_resolve_success(host, task_id)
        self._signal((host or "").lower(), "resolve", True)
        return recovered

    def transfer_finished(self, host: str, stream_key: str, *, ok: bool) -> None:
        concurrency_auditor.record_stream_finished(host, stream_key)
        if ok:
            self._signal((host or "").lower(), "data", True)

    def transfer_progressing(self, host: str) -> None:
        """Bytes are flowing from ``host``: lets Rust reopen it after a cooldown
        without waiting for a whole file to finish."""
        clean = (host or "").lower().strip()
        if self.mode() == "python" or not clean or clean in _LOOPBACK:
            return
        entry = self._rust_status(clean) or {}
        if entry.get("data_state") in ("open", "half_open") and not entry.get("cooling_down"):
            self._signal(clean, "data", True, progress=True)

    def record_response_headers(self, host: str, task_id: str, headers: dict[str, Any]) -> None:
        """Record rate-limit / Retry-After response headers against the host breaker."""
        concurrency_auditor.record_response_headers(host, task_id, headers)

    def reset(self, host: str, reason: str = "manual_reset") -> bool:
        cleared = concurrency_auditor.reset_breaker(host, reason=reason)
        if self.mode() != "python" and host:
            if self._rpc("orchestrator_reset_host", {"host": host.lower()}) is not None:
                with self._lock:
                    self._status_at = 0.0
        return cleared

    # -- unified facade (eliminates direct concurrency_auditor callers) --------

    def attach_store(self, store: Any, data_dir: Any) -> None:
        concurrency_auditor.attach_store(store, data_dir)

    def save_all_profiles(self) -> None:
        for prof in concurrency_auditor.list_profiles():
            concurrency_auditor.save_profile(prof.host)

    def close(self) -> None:
        concurrency_auditor.close()

    def get_profile(self, host: str) -> Any:
        return concurrency_auditor.get_profile(host)

    def verified_ceiling(self, host: str) -> int:
        return int(concurrency_auditor.get_profile(host).verified_ceiling)

    def cooldown_remaining(self, host: str) -> tuple[float, str]:
        """Return (remaining_seconds, state_label) using the active host-control mode."""
        if self.mode() == "python":
            snap = concurrency_auditor.breaker_snapshot(host)
            return max(0.0, float(snap.get("cooldown_remaining") or 0.0)), str(snap.get("state") or "normal")
        status = self.cooldown(host)
        if status.in_cooldown:
            return max(0.0, float(status.remaining_seconds)), status.state
        return 0.0, status.state

    def record_stream_started(self, host: str, stream_id: str) -> None:
        concurrency_auditor.record_stream_started(host, stream_id)
        concurrency_auditor.detect_preemption(host, stream_id)

    def record_stream_progress(self, host: str, stream_id: str, byte_count: int, speed_bps: float) -> None:
        concurrency_auditor.update_stream_progress(host, stream_id, byte_count, speed_bps)

    def record_speed_dip(
        self, host: str, stream_id: str, current_speed: float, baseline_speed: float, reason: str
    ) -> None:
        concurrency_auditor.record_speed_dip(host, stream_id, current_speed, baseline_speed, reason)


host_control = HostControl()

"""One long-lived transfer-core process, shared by every transfer.

The core used to be spawned per file: a fifty-file package meant fifty process
launches and fifty cold connection pools, and pausing meant killing the process
mid-write. A session keeps one process alive, so transfers to the same host
reuse connections and a pause asks the transfer to stop instead.

Messages are line-delimited JSON on the process's stdin and stdout. A single
reader thread demultiplexes what comes back: progress notifications are routed
by transfer id, responses by request id, and each waiting transfer reads from
its own queue.
"""

from __future__ import annotations

import atexit
import itertools
import json
import os
import queue
import subprocess
import threading
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Callable

from .platform import subprocess_creationflags
from .telemetry import telemetry_bus

# Sent to a waiting transfer when the process dies with its request in flight.
_PROCESS_LOST = object()
# Sent to wake wait_for_result immediately when pause/cancel is signaled.
_CONTROL_WAKEUP = object()

_CORE_PATH_CACHE: tuple[str, Path | None] | None = None


def find_transfer_core() -> Path | None:
    global _CORE_PATH_CACHE
    configured = os.environ.get("TRANSFER_CORE_PATH") or ""
    cached = _CORE_PATH_CACHE
    if cached is not None and cached[0] == configured and cached[1] is not None and cached[1].is_file():
        return cached[1]
    if configured:
        cfg_path = Path(configured)
        if cfg_path.is_file():
            _CORE_PATH_CACHE = (configured, cfg_path)
            return cfg_path
    name = "transfer-core.exe" if os.name == "nt" else "transfer-core"
    root = Path(__file__).resolve().parents[1]
    candidates: list[Path] = []
    for base in (root, Path.cwd()):
        candidates.append(base / "src-tauri" / "target" / "release" / name)
        candidates.append(base / "src-tauri" / "target" / "debug" / name)
    existing = [path for path in candidates if path and path.is_file()]
    found = max(existing, key=lambda p: p.stat().st_mtime) if existing else None
    if found is not None:
        _CORE_PATH_CACHE = (configured, found)
    return found


class CoreUnavailable(RuntimeError):
    """The transfer-core binary could not be found or started."""


class CoreSession:
    """Owns the core process and routes messages to and from it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._process: subprocess.Popen[str] | None = None
        self._ids = itertools.count(1)
        self._pending: dict[int, queue.Queue[Any]] = {}
        self._transfers: dict[str, queue.Queue[Any]] = {}
        self.generation = 0
        self._stderr_tail: deque[str] = deque(maxlen=50)
        self._reader: threading.Thread | None = None

    # ── process lifecycle ────────────────────────────────────────────────

    def available(self) -> bool:
        return find_transfer_core() is not None

    def is_alive(self) -> bool:
        """True if the underlying transfer-core subprocess is currently running."""
        with self._lock:
            process = self._process
            return process is not None and process.poll() is None

    def prewarm(self) -> bool:
        """Start the transfer-core subprocess ahead of the first download."""
        with self._lock:
            try:
                self._start_locked()
                return True
            except CoreUnavailable:
                return False

    def _start_locked(self) -> subprocess.Popen[str]:
        process = self._process
        if process is not None and process.poll() is None:
            return process
        binary = find_transfer_core()
        if binary is None:
            raise CoreUnavailable("Rust transfer-core binary is unavailable")
        from .platform import host_subprocess_env
        env = host_subprocess_env()
        env["MOSSDL_EXIT_ON_STDIN_EOF"] = "1"
        process = subprocess.Popen(
            [str(binary)],
            text=True,
            encoding="utf-8",
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=1,
            env=env,
            creationflags=subprocess_creationflags(),
        )
        self._process = process
        # Which build runs matters when reading speeds: an unoptimised core once
        # capped MEGA/Transfer.it decryption at ~40 MB/s.
        debug_build = binary.parent.name.lower() == "debug"
        telemetry_bus.record(
            level="INFO", subsystem="engine:transport", tier="engine",
            message=f"[CORE_STARTED] {'debug' if debug_build else 'release'} transfer-core: {binary}",
            context={"path": str(binary), "debug_build": debug_build, "pid": process.pid},
        )
        # Anything the old process held (its tunnels) is gone with it.
        self.generation += 1
        self._reader = threading.Thread(target=self._read_stdout, args=(process,), daemon=True)
        self._reader.start()
        threading.Thread(target=self._read_stderr, args=(process,), daemon=True).start()
        return process

    def close(self) -> None:
        """Close stdin so the core finishes in flight work, then make sure it exits."""
        with self._lock:
            process, self._process = self._process, None
        if process is None or process.poll() is not None:
            return
        try:
            if process.stdin and not process.stdin.closed:
                process.stdin.close()
        except OSError:
            pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        for pipe in (process.stdout, process.stderr):
            try:
                if pipe and not pipe.closed:
                    pipe.close()
            except OSError:
                pass

    # ── reading ──────────────────────────────────────────────────────────

    def _read_stdout(self, process: subprocess.Popen[str]) -> None:
        try:
            for line in iter(process.stdout.readline, ""):
                line = line.strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                self._route(message)
        except (OSError, ValueError):
            pass
        finally:
            self._abandon_pending(process)

    def _route(self, message: dict[str, Any]) -> None:
        if message.get("method") == "progress":
            params = message.get("params") or {}
            inbox = self._transfers.get(str(params.get("transfer_id") or ""))
            if inbox is not None:
                inbox.put(message)
            return
        request_id = message.get("id")
        if isinstance(request_id, int):
            inbox = self._pending.pop(request_id, None)
            if inbox is not None:
                inbox.put(message)

    def _read_stderr(self, process: subprocess.Popen[str]) -> None:
        try:
            for line in iter(process.stderr.readline, ""):
                if line.strip():
                    self._stderr_tail.append(line.rstrip())
                if line.startswith('{"details":'):
                    self._record_range_event(line)
        except (OSError, ValueError):
            pass

    @staticmethod
    def _record_range_event(line: str) -> None:
        try:
            event = json.loads(line)
        except ValueError:
            telemetry_bus.record(
                level="DEBUG", subsystem="engine:concurrency",
                message="[RANGE_TELEMETRY_REJECTED] Invalid core telemetry frame",
            )
            return
        name = event.get("event")
        details = event.get("details")
        if isinstance(name, str) and name.startswith("range_") and isinstance(details, dict):
            telemetry_bus.record(
                level="DEBUG", subsystem="engine:concurrency", message=name,
                context={"transfer_id": event.get("transfer_id"), **details},
            )

    def _abandon_pending(self, process: subprocess.Popen[str]) -> None:
        """Wake every waiting transfer once the process can no longer answer."""
        for inbox in list(self._pending.values()):
            inbox.put(_PROCESS_LOST)
        self._pending.clear()
        for inbox in list(self._transfers.values()):
            inbox.put(_PROCESS_LOST)
        with self._lock:
            if self._process is process:
                self._process = None
        # A crashed core leaves its pipes behind; the next session opens new
        # ones, so these would otherwise accumulate for the engine's lifetime.
        for pipe in (process.stdin, process.stdout, process.stderr):
            try:
                if pipe and not pipe.closed:
                    pipe.close()
            except (OSError, ValueError):
                pass

    def stderr_tail(self) -> str:
        return "\n".join(self._stderr_tail)

    # ── sending ──────────────────────────────────────────────────────────

    def _send_locked(self, process: subprocess.Popen[str], payload: dict[str, Any]) -> None:
        if process.stdin is None or process.stdin.closed:
            raise CoreUnavailable("Rust transfer-core is not accepting requests")
        process.stdin.write(json.dumps(payload) + "\n")
        process.stdin.flush()

    def start_download(self, params: dict[str, Any], *, method: str = "download") -> tuple[str, queue.Queue[Any]]:
        """Send a download (or hls_download) request, returning its transfer id and inbox."""
        transfer_id = uuid.uuid4().hex
        params = {**params, "transfer_id": transfer_id}
        inbox: queue.Queue[Any] = queue.Queue()
        with self._lock:
            process = self._start_locked()
            request_id = next(self._ids)
            self._pending[request_id] = inbox
            self._transfers[transfer_id] = inbox
            try:
                self._send_locked(process, {
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": method,
                    "params": params,
                })
            except Exception:
                self._pending.pop(request_id, None)
                self._transfers.pop(transfer_id, None)
                raise
        return transfer_id, inbox

    def request(self, method: str, params: dict[str, Any], timeout: float) -> tuple[Any, int]:
        """One request and its answer, with the process generation that gave it."""
        inbox: queue.Queue[Any] = queue.Queue()
        with self._lock:
            process = self._start_locked()
            generation = self.generation
            request_id = next(self._ids)
            self._pending[request_id] = inbox
            try:
                self._send_locked(process, {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
            except Exception:
                self._pending.pop(request_id, None)
                raise
        try:
            message = inbox.get(timeout=timeout)
        except queue.Empty:
            raise CoreUnavailable(f"Rust transfer-core did not answer {method} within {timeout:.0f}s") from None
        finally:
            self._pending.pop(request_id, None)
        if message is _PROCESS_LOST:
            raise CoreUnavailable("Rust transfer-core stopped before answering")
        if message.get("error"):
            raise RuntimeError(str((message["error"] or {}).get("message") or message["error"]))
        return message.get("result"), generation

    def stop(self, transfer_id: str, *, cancel: bool) -> None:
        """Ask a running transfer to stop. Never raises: it is best effort."""
        with self._lock:
            process = self._process
            if process is None or process.poll() is not None:
                return
            try:
                self._send_locked(process, {
                    "jsonrpc": "2.0",
                    "id": next(self._ids),
                    "method": "cancel" if cancel else "pause",
                    "params": {"transfer_id": transfer_id},
                })
            except Exception:
                pass

    def set_bandwidth(self, rate: int) -> None:
        """Apply a new total speed cap to a running core; a new one gets it per download."""
        with self._lock:
            process = self._process
            if process is None or process.poll() is not None:
                return
            try:
                self._send_locked(process, {
                    "jsonrpc": "2.0",
                    "id": next(self._ids),
                    "method": "set_bandwidth",
                    "params": {"bytes_per_second": rate},
                })
            except (CoreUnavailable, OSError, ValueError) as exc:
                telemetry_bus.record(
                    level="WARN", subsystem="engine:concurrency",
                    message="[SPEED_CAP_NOT_APPLIED] Running transfers keep the previous cap",
                    context={"bytes_per_second": rate, "reason": str(exc)},
                )

    def finish(self, transfer_id: str) -> None:
        self._transfers.pop(transfer_id, None)


_SESSION: CoreSession | None = None
_SESSION_LOCK = threading.Lock()


def session() -> CoreSession:
    """The process-wide core session."""
    global _SESSION
    with _SESSION_LOCK:
        if _SESSION is None:
            _SESSION = CoreSession()
            atexit.register(_SESSION.close)
        return _SESSION


def wait_for_result(
    inbox: "queue.Queue[Any]",
    *,
    progress: Callable[[int], None] | None,
    on_total: Callable[[int], None] | None = None,
    should_pause: Callable[[], bool],
    should_cancel: Callable[[], bool],
    request_stop: Callable[[bool], None],
    register_wakeup: Callable[[Callable[[], None]], Callable[[], None]] | None = None,
) -> dict[str, Any]:
    """Consume a transfer's messages until it reports an outcome.

    Pause and cancel are asked for once each; the core answers with its own
    outcome, so the transfer always ends by reporting rather than by being
    killed part way through a write.
    """
    requested_stop = None
    unregister = None
    if register_wakeup is not None:
        unregister = register_wakeup(lambda: inbox.put(_CONTROL_WAKEUP))
    wait_timeout = 2.0 if unregister is not None else 0.1
    try:
        while True:
            cancel = should_cancel()
            if (cancel and requested_stop is not True) or (requested_stop is None and should_pause()):
                request_stop(cancel)
                requested_stop = cancel
            try:
                message = inbox.get(timeout=wait_timeout)
            except queue.Empty:
                continue
            if message is _CONTROL_WAKEUP:
                continue
            if message is _PROCESS_LOST:
                raise CoreUnavailable("Rust transfer-core stopped before answering")
            if message.get("method") == "progress":
                params = message.get("params") or {}
                total = params.get("total")
                if total is not None and on_total is not None:
                    on_total(int(total))
                recorded = params.get("bytes")
                if recorded is not None and progress is not None:
                    progress(int(recorded))
                continue
            return message
    finally:
        if unregister is not None:
            try:
                unregister()
            except Exception:
                pass


__all__ = [
    "CoreSession",
    "CoreUnavailable",
    "find_transfer_core",
    "session",
    "wait_for_result",
]

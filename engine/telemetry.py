"""Unified engine-wide structured telemetry bus and redaction core.

Provides an always-on in-memory ring buffer (5,000 entries) and rotating disk JSONL file
for high-fidelity diagnostic tracing across Engine, Shell, and UI tiers.
Ensures zero-leak recursive secret scrubbing on all logged context and URLs.
"""

from __future__ import annotations

import atexit
import collections
from contextlib import contextmanager
import contextvars
import json
import logging
import os
import queue
import re
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Deque, List, Optional, Union
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# Levels in ascending severity
LOG_LEVELS = ("TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL")
_LEVEL_WEIGHTS = {lvl: idx for idx, lvl in enumerate(LOG_LEVELS)}

_EXACT_SECRET_KEYS = {
    "authorization",
    "cookie",
    "cookies",
    "set-cookie",
    "password",
    "token",
    "tokens",
    "secret",
    "secrets",
    "sig",
    "signature",
    "signed_url",
    "credential",
    "credential_ref",
    "api_key",
    "apikey",
    "x-api-key",
    "bearer",
    "session",
    "session_id",
    "auth",
    "key",
    "expires",
    "access_token",
    "refresh_token",
    "x-amz-signature",
    "x-amz-credential",
    "x-amz-security-token",
}

_SECRET_SUBSTRINGS = {
    "password",
    "token",
    "secret",
    "cookie",
    "api_key",
    "apikey",
    "credential",
    "session_id",
    "bearer",
    "authorization",
    "continuation",
    "signature",
    "x-amz-",
}

_URL_PATTERN = re.compile(r"(?i)\b(?:https?|ftp|socks[45][ah]?)://[^\s\"'<>)\]]+")
_BEARER_PATTERN = re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{6,}")
_HEADER_SECRET_PATTERN = re.compile(
    r"(?i)\b((?:authorization|cookie|set-cookie|x-api-key|password|api[_-]?key)\s*[:=]\s*)([^\s,;\"'&]+(?:\s+[^\s,;\"'&]+)?)"
)
_INLINE_AUTH_HEADER_PATTERN = re.compile(
    r"(?i)\b((?:authorization|cookie|set-cookie|x-api-key)\s*:\s*)([^\r\n;]+)"
)


def _is_sensitive_key(key: str) -> bool:
    k_lower = key.lower()
    return k_lower in _EXACT_SECRET_KEYS or any(sub in k_lower for sub in _SECRET_SUBSTRINGS)


def redact_text_secrets(text: str) -> str:
    """Scrub URLs (userinfo + sensitive query params), Bearer tokens, and auth headers in free text."""
    if not text:
        return text
    if "://" in text:
        text = _URL_PATTERN.sub(lambda m: _redact_url_query_tokens(m.group(0)), text)
    if ":" in text or "=" in text or "bearer" in text.lower():
        text = _INLINE_AUTH_HEADER_PATTERN.sub(r"\1[REDACTED]", text)
        text = _BEARER_PATTERN.sub(r"\1[REDACTED]", text)
        text = _HEADER_SECRET_PATTERN.sub(lambda m: f"{m.group(1)}[REDACTED]", text)
    return text


def redact_telemetry_data(value: Any) -> Any:
    """Recursively redact sensitive keys and tokenized query parameters from data."""
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            k_str = str(k)
            if _is_sensitive_key(k_str):
                sanitized[k_str] = "[REDACTED]"
            else:
                sanitized[k_str] = redact_telemetry_data(v)
        return sanitized

    if isinstance(value, (list, tuple, set)):
        return [redact_telemetry_data(item) for item in value]

    if isinstance(value, str):
        if value.startswith(("http://", "https://", "ftp://", "socks5://", "socks5h://")) and " " not in value:
            return _redact_url_query_tokens(value)
        return redact_text_secrets(value)

    return value


def _redact_url_query_tokens(url_str: str) -> str:
    """Scrub URL userinfo passwords and sensitive query parameters while preserving host/path."""
    try:
        parsed = urlsplit(url_str)
        netloc = parsed.netloc
        if "@" in netloc:
            userinfo, hostinfo = netloc.rsplit("@", 1)
            if ":" in userinfo:
                user, _pw = userinfo.split(":", 1)
                netloc = f"{user}:[REDACTED]@{hostinfo}"
            else:
                netloc = f"[REDACTED]@{hostinfo}"
        if not parsed.query:
            if netloc == parsed.netloc:
                return url_str
            return urlunsplit((parsed.scheme, netloc, parsed.path, "", parsed.fragment))
        query_pairs = parse_qsl(parsed.query, keep_blank_values=True)
        sanitized_pairs = [
            (qk, "[REDACTED]") if _is_sensitive_key(qk) else (qk, qv)
            for qk, qv in query_pairs
        ]
        new_query = urlencode(sanitized_pairs, safe="[]")
        return urlunsplit((parsed.scheme, netloc, parsed.path, new_query, parsed.fragment))
    except Exception:
        return "<url-redacted>"



_DEFAULT_SESSION_ID = f"py-{os.getpid()}"
_current_req_id: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("telemetry_req_id", default=None)
_current_task_id: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("telemetry_task_id", default=None)
_current_interaction_id: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("telemetry_interaction_id", default=None)


def current_session_id() -> str:
    """Return the active cross-tier session ID propagated by the Rust shell."""
    return os.environ.get("MOSSDL_SESSION_ID") or _DEFAULT_SESSION_ID


@contextmanager
def bind_log_context(
    *,
    req_id: Optional[str] = None,
    task_id: Optional[str] = None,
    interaction_id: Optional[str] = None,
):
    """Bind correlation IDs for all telemetry events recorded in this context."""
    tok_req = _current_req_id.set(req_id) if req_id is not None else None
    tok_task = _current_task_id.set(task_id) if task_id is not None else None
    tok_ix = _current_interaction_id.set(interaction_id) if interaction_id is not None else None
    try:
        yield
    finally:
        if tok_req is not None:
            _current_req_id.reset(tok_req)
        if tok_task is not None:
            _current_task_id.reset(tok_task)
        if tok_ix is not None:
            _current_interaction_id.reset(tok_ix)


def extract_correlation_task_id(params: Any) -> Optional[str]:
    """Extract the best correlation entity ID from RPC params (task, batch, archive job, challenge, node)."""
    if not isinstance(params, dict):
        return None
    for key in ("task_id", "id", "job_id", "batch_id", "challenge_id", "node_id"):
        val = params.get(key)
        if isinstance(val, str) and val:
            return val
    ids = params.get("ids")
    if isinstance(ids, (list, tuple)) and ids and isinstance(ids[0], str) and ids[0]:
        return ids[0]
    return None


def spawn_thread_with_context(
    target: Callable[..., Any],
    *,
    args: tuple[Any, ...] = (),
    kwargs: Optional[dict[str, Any]] = None,
    name: Optional[str] = None,
    daemon: bool = True,
) -> threading.Thread:
    """Spawn a worker thread inheriting active telemetry contextvars (req_id, task_id, interaction_id)."""
    ctx = contextvars.copy_context()
    kw = dict(kwargs or {})

    def _runner() -> Any:
        return ctx.run(target, *args, **kw)

    t = threading.Thread(target=_runner, name=name, daemon=daemon)
    t.start()
    return t


@dataclass(slots=True)
class LogEvent:
    """Structured telemetry record matching the cross-tier contract."""
    id: int
    timestamp: str
    epoch_ms: int
    level: str
    tier: str
    subsystem: str
    message: str
    context: Optional[dict[str, Any]] = None
    error: Optional[dict[str, Any]] = None
    duration_ms: Optional[float] = None
    session_id: Optional[str] = None
    req_id: Optional[str] = None
    task_id: Optional[str] = None
    interaction_id: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "id": self.id,
            "timestamp": self.timestamp,
            "epoch_ms": self.epoch_ms,
            "level": self.level,
            "tier": self.tier,
            "subsystem": self.subsystem,
            "message": self.message,
            "context": self.context,
            "error": self.error,
            "duration_ms": self.duration_ms,
        }
        if self.session_id:
            payload["session_id"] = self.session_id
        if self.req_id:
            payload["req_id"] = self.req_id
        if self.task_id:
            payload["task_id"] = self.task_id
        if self.interaction_id:
            payload["interaction_id"] = self.interaction_id
        return payload


def _default_log_rotation() -> tuple[int, int]:
    """Return default (max_bytes, backup_count), capped tighter in frozen release builds."""
    is_frozen = bool(getattr(sys, "frozen", False))
    default_max = (10 * 1024 * 1024) if is_frozen else (50 * 1024 * 1024)
    default_backups = 2 if is_frozen else 3
    env_max = os.environ.get("MOSSDL_TELEMETRY_MAX_BYTES")
    env_backups = os.environ.get("MOSSDL_TELEMETRY_BACKUP_COUNT")
    try:
        max_bytes = int(env_max) if env_max else default_max
    except ValueError:
        max_bytes = default_max
    try:
        backup_count = int(env_backups) if env_backups else default_backups
    except ValueError:
        backup_count = default_backups
    return max(1024, max_bytes), max(1, backup_count)


class EngineTelemetryBus:
    """Central thread-safe telemetry bus buffering events and rotating disk logs."""

    def __init__(
        self,
        capacity: int = 5000,
        log_file: Optional[Union[str, Path]] = None,
        max_bytes: Optional[int] = None,
        backup_count: Optional[int] = None,
    ) -> None:
        default_max_bytes, default_backup_count = _default_log_rotation()
        self._capacity = capacity
        self._buffer: Deque[LogEvent] = collections.deque(maxlen=capacity)
        self._lock = threading.RLock()
        self._seq_id = 0
        self._max_bytes = default_max_bytes if max_bytes is None else max_bytes
        self._backup_count = default_backup_count if backup_count is None else backup_count
        self._log_file: Optional[Path] = Path(log_file) if log_file else None
        self._listeners: List[Callable[[LogEvent], None]] = []
        self._disk_queue: queue.SimpleQueue[Any] = queue.SimpleQueue()
        self._writer_started = False
        self._writer_fh: Any = None
        self._writer_path: Optional[Path] = None
        self._writer_bytes = 0

        if self._log_file:
            try:
                self._log_file.parent.mkdir(parents=True, exist_ok=True)
            except Exception:
                pass
        atexit.register(self._flush_on_exit)

    def _flush_on_exit(self) -> None:
        self.flush(close=True)

    def set_log_file(self, log_file: Union[str, Path]) -> None:
        """Update the persistent log file destination."""
        self.flush(close=True)
        with self._lock:
            self._log_file = Path(log_file)
            try:
                self._log_file.parent.mkdir(parents=True, exist_ok=True)
            except Exception:
                pass

    def clear_log_file(self, expected: Union[str, Path, None] = None) -> None:
        """Close the active log file and detach it so late background events cannot re-open it."""
        with self._lock:
            if expected is not None and self._log_file != Path(expected):
                return
            self._log_file = None
        self.flush(close=True)

    def flush(self, timeout: float = 2.0, close: bool = False) -> None:
        """Wait for all queued disk telemetry records to be written and flushed."""
        if not self._writer_started:
            return
        done = threading.Event()
        self._disk_queue.put((done, close))
        done.wait(timeout=timeout)

    def add_listener(self, listener: Callable[[LogEvent], None]) -> None:
        """Register a callback invoked on each new log event."""
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def remove_listener(self, listener: Callable[[LogEvent], None]) -> None:
        """Unregister a listener callback."""
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def record(
        self,
        level: str,
        subsystem: str,
        message: str,
        context: Optional[dict[str, Any]] = None,
        error: Optional[dict[str, Any]] = None,
        duration_ms: Optional[float] = None,
        tier: str = "engine",
        req_id: Optional[str] = None,
        task_id: Optional[str] = None,
        interaction_id: Optional[str] = None,
    ) -> int:
        """Record a structured event into the ring buffer and rotating disk file."""
        level_normalized = level.upper() if level else "INFO"
        if level_normalized not in _LEVEL_WEIGHTS:
            level_normalized = "INFO"

        now = time.time()
        now_ms = int(now * 1000)
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))

        sanitized_context = redact_telemetry_data(context) if context is not None else None
        sanitized_error = redact_telemetry_data(error) if error is not None else None
        sanitized_message = redact_telemetry_data(message) if message else ""

        eff_req_id = req_id or _current_req_id.get()
        eff_task_id = task_id or _current_task_id.get()
        eff_interaction_id = interaction_id or _current_interaction_id.get()
        if not eff_task_id and isinstance(sanitized_context, dict):
            raw_tid = sanitized_context.get("task_id")
            if isinstance(raw_tid, str) and raw_tid:
                eff_task_id = raw_tid
        if not eff_interaction_id and isinstance(sanitized_context, dict):
            raw_ix = sanitized_context.get("interaction_id")
            if isinstance(raw_ix, str) and raw_ix:
                eff_interaction_id = raw_ix

        with self._lock:
            self._seq_id += 1
            event_id = self._seq_id

            event = LogEvent(
                id=event_id,
                timestamp=now_iso,
                epoch_ms=now_ms,
                level=level_normalized,
                tier=tier,
                subsystem=subsystem or "engine:core",
                message=sanitized_message,
                context=sanitized_context,
                error=sanitized_error,
                duration_ms=round(duration_ms, 2) if duration_ms is not None else None,
                session_id=current_session_id(),
                req_id=eff_req_id,
                task_id=eff_task_id,
                interaction_id=eff_interaction_id,
            )

            self._buffer.append(event)
            self._write_to_disk_locked(event)

            # Fire listeners safely
            listeners = list(self._listeners)

        if level_normalized in {"ERROR", "FATAL"} and self._log_file is not None:
            self.flush()

        for callback in listeners:
            try:
                callback(event)
            except Exception:
                pass

        return event_id

    def query(
        self,
        since_id: Optional[int] = None,
        min_level: Optional[str] = None,
        subsystem: Optional[str] = None,
        limit: int = 200,
    ) -> List[dict[str, Any]]:
        """Query buffered log events with filtering and pagination."""
        min_weight = _LEVEL_WEIGHTS.get(min_level.upper(), 0) if min_level else 0
        limit = max(1, min(limit, self._capacity))

        with self._lock:
            matched: List[dict[str, Any]] = []
            for event in self._buffer:
                if since_id is not None and event.id <= since_id:
                    continue
                if _LEVEL_WEIGHTS.get(event.level, 0) < min_weight:
                    continue
                if subsystem and not self._subsystem_matches(event.subsystem, subsystem):
                    continue

                matched.append(event.to_dict())
                if len(matched) >= limit:
                    break

            return matched

    def _subsystem_matches(self, event_subsystem: str, filter_pattern: str) -> bool:
        """Check if an event's subsystem matches the filter pattern (supports * wildcard)."""
        if filter_pattern == "*" or filter_pattern == event_subsystem:
            return True
        if filter_pattern.endswith("*"):
            prefix = filter_pattern[:-1]
            return event_subsystem.startswith(prefix)
        return False

    def clear(self) -> None:
        """Clear the in-memory ring buffer (does not delete disk files)."""
        with self._lock:
            self._buffer.clear()

    def export_snapshot(self, target_path: Optional[Union[str, Path]] = None) -> str:
        """Export all current buffered events to a target JSON file path or a default snapshot."""
        with self._lock:
            events = [e.to_dict() for e in self._buffer]

        if not target_path:
            target_dir = self._log_file.parent if self._log_file else Path.cwd()
            target_path = target_dir / f"telemetry_export_{int(time.time())}.json"
        else:
            target_path = Path(target_path)

        target_path.parent.mkdir(parents=True, exist_ok=True)
        with open(target_path, "w", encoding="utf-8") as f:
            json.dump({"exported_at": time.time(), "total_events": len(events), "events": events}, f, indent=2)

        return str(target_path)

    def _write_to_disk_locked(self, event: LogEvent) -> None:
        """Enqueue a structured log event for the persistent background disk writer."""
        if not self._log_file:
            return
        if event.level in {"DEBUG", "TRACE"} and os.environ.get("MOSSDL_DEBUG_TELEMETRY") != "1":
            return
        if not self._writer_started:
            self._writer_started = True
            threading.Thread(
                target=self._disk_writer_loop,
                name="telemetry-disk-writer",
                daemon=True,
            ).start()
        try:
            self._disk_queue.put_nowait((self._log_file, event))
        except Exception:
            pass

    def _close_writer_handle(self) -> None:
        if self._writer_fh is not None:
            try:
                self._writer_fh.flush()
                self._writer_fh.close()
            except Exception:
                pass
            self._writer_fh = None
            self._writer_path = None
            self._writer_bytes = 0

    def _disk_writer_loop(self) -> None:
        while True:
            try:
                timeout = None if self._writer_fh is None else 0.05
                item = self._disk_queue.get(timeout=timeout)
            except queue.Empty:
                self._close_writer_handle()
                continue
            batch: list[Any] = [item]
            while len(batch) < 256:
                try:
                    batch.append(self._disk_queue.get_nowait())
                except queue.Empty:
                    break
            flushes: list[tuple[threading.Event, bool]] = []
            for entry in batch:
                if isinstance(entry, tuple) and len(entry) == 2 and isinstance(entry[0], threading.Event):
                    flushes.append(entry)
                    continue
                target_path, payload = entry
                try:
                    line = (
                        payload
                        if isinstance(payload, str)
                        else json.dumps(payload.to_dict(), separators=(",", ":")) + "\n"
                    )
                    if self._writer_path != target_path or self._writer_fh is None:
                        self._close_writer_handle()
                        target_path.parent.mkdir(parents=True, exist_ok=True)
                        self._writer_bytes = target_path.stat().st_size if target_path.exists() else 0
                        self._writer_fh = open(target_path, "a", encoding="utf-8", buffering=65536)
                        self._writer_path = target_path
                    if self._writer_bytes >= self._max_bytes:
                        self._close_writer_handle()
                        self._rotate_path(target_path)
                        self._writer_fh = open(target_path, "a", encoding="utf-8", buffering=65536)
                        self._writer_path = target_path
                        self._writer_bytes = 0
                    self._writer_fh.write(line)
                    self._writer_bytes += len(line.encode("utf-8"))
                except Exception:
                    self._close_writer_handle()
            if flushes:
                if any(should_close for _, should_close in flushes):
                    self._close_writer_handle()
                elif self._writer_fh is not None:
                    try:
                        self._writer_fh.flush()
                    except Exception:
                        self._close_writer_handle()
                for done, _ in flushes:
                    done.set()

    def _rotate_path(self, target_path: Path) -> None:
        """Rotate existing disk files (e.g. engine.jsonl -> engine.jsonl.1)."""
        try:
            for i in range(self._backup_count - 1, 0, -1):
                sfn = target_path.with_name(f"{target_path.name}.{i}")
                dfn = target_path.with_name(f"{target_path.name}.{i + 1}")
                if sfn.exists():
                    sfn.rename(dfn)
            if target_path.exists():
                dfn = target_path.with_name(f"{target_path.name}.1")
                target_path.rename(dfn)
        except Exception:
            pass


# Global singleton telemetry bus
telemetry_bus = EngineTelemetryBus()


class TelemetryLoggingHandler(logging.Handler):
    """Standard library logging Handler that forwards log records to the telemetry bus."""

    def __init__(self, bus: EngineTelemetryBus = telemetry_bus) -> None:
        super().__init__()
        self.bus = bus

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level_name = "INFO"
            if record.levelno >= logging.CRITICAL:
                level_name = "FATAL"
            elif record.levelno >= logging.ERROR:
                level_name = "ERROR"
            elif record.levelno >= logging.WARNING:
                level_name = "WARN"
            elif record.levelno >= logging.INFO:
                level_name = "INFO"
            elif record.levelno >= logging.DEBUG:
                level_name = "DEBUG"
            else:
                level_name = "TRACE"

            error_info = None
            if record.exc_info and record.exc_info[0]:
                exc_type, exc_val, exc_tb = record.exc_info
                import traceback
                error_info = {
                    "type": getattr(exc_type, "__name__", "Exception"),
                    "message": str(exc_val),
                    "stack": "".join(traceback.format_exception(exc_type, exc_val, exc_tb)),
                }

            context = {
                "logger": record.name,
                "module": record.module,
                "file": record.filename,
                "line": record.lineno,
                "func": record.funcName,
                "thread_name": record.threadName,
            }

            self.bus.record(
                level=level_name,
                subsystem=f"engine:{record.name}",
                message=record.getMessage(),
                context=context,
                error=error_info,
            )
        except Exception:
            self.handleError(record)


_hooks_installed = False


def install_telemetry_hooks(bus: EngineTelemetryBus = telemetry_bus) -> None:
    """Attach telemetry handler to the root logger and intercept global uncaught exceptions."""
    global _hooks_installed
    if _hooks_installed:
        return
    _hooks_installed = True

    # Attach handler to root logger
    root_logger = logging.getLogger()
    handler = TelemetryLoggingHandler(bus)
    root_logger.addHandler(handler)

    # Global uncaught exception hooks
    original_excepthook = sys.excepthook

    def _global_excepthook(exc_type, exc_val, exc_tb):
        import traceback
        if issubclass(exc_type, KeyboardInterrupt):
            bus.record(level="INFO", subsystem="engine:teardown", message="Stopped by keyboard interrupt")
            if original_excepthook:
                original_excepthook(exc_type, exc_val, exc_tb)
            return
        bus.record(
            level="FATAL",
            subsystem="engine:uncaught",
            message=f"Uncaught exception: {str(exc_val) or exc_type.__name__}",
            error={
                "type": getattr(exc_type, "__name__", "Exception"),
                "message": str(exc_val),
                "stack": "".join(traceback.format_exception(exc_type, exc_val, exc_tb)),
            },
        )
        if original_excepthook:
            original_excepthook(exc_type, exc_val, exc_tb)

    sys.excepthook = _global_excepthook

    # Thread uncaught exception hook (Python 3.8+)
    if hasattr(threading, "excepthook"):
        original_thread_excepthook = threading.excepthook

        def _thread_excepthook(args):
            import traceback
            bus.record(
                level="FATAL",
                subsystem="engine:thread_uncaught",
                message=f"Uncaught thread exception in {args.thread.name}: {args.exc_value}",
                error={
                    "type": getattr(args.exc_type, "__name__", "Exception"),
                    "message": str(args.exc_value),
                    "stack": "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)),
                },
                context={"thread_name": args.thread.name},
            )
            if original_thread_excepthook:
                original_thread_excepthook(args)

        threading.excepthook = _thread_excepthook

    bus.record(
        level="INFO",
        subsystem="engine:telemetry",
        message="Telemetry diagnostic bus initialized and hooks attached",
        context={"pid": os.getpid(), "python_version": sys.version.split()[0]},
    )

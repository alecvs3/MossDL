"""Shared constants, state sets, and small helpers for EngineService and its extracted modules."""
from __future__ import annotations

import threading
from typing import Any, Callable
from urllib.parse import urlsplit

from .models import DownloadTask
from .url_cleanup import strip_tracking_params

_DIAGNOSTIC_SECRET_KEYS = {
    "authorization", "cookie", "cookies", "password", "token", "secret",
    "signature", "signed_url", "credential", "credential_ref",
}
# A download waiting for a host's free limit: the longest wait, and how often one download may do it.
_LONGEST_QUOTA_WAIT, _MOST_QUOTA_WAITS = 24 * 3600, 12


def _waits_for_free_limit(task: DownloadTask) -> bool:
    """Whether the engine chose this start time because of a free limit, rather than the user."""
    until = (task.user_challenge or {}).get("free_limit_until")
    return until is not None and until == task.scheduled_at


_API_SCOPES = {"read", "enqueue", "account_admin", "diagnostics", "provider_admin", "worker_control"}
_TERMINAL_TASK_STATES = {"completed", "canceled"}
_ACTIVATABLE_TASK_STATES = {"queued", "paused", "needs_user"}
_RUNNING_TASK_STATES = {"resolving", "preflight", "downloading", "verifying", "postprocessing", "retrying", "running"}

# Integrity states that count as "good enough to continue".
_INTEGRITY_PASS_STATES = {"verified", "size_verified"}

# Upper bound on the multipart payload-admission barrier.
_MULTIPART_ADMISSION_TIMEOUT_SECONDS = 120.0

# Archive job states that do NOT block a fresh attempt.
_ARCHIVE_RETRYABLE_STATES = {"failed", "canceled"}
_ARCHIVE_OUTCOME_CODES = {
    "ArchiveFailed": "ARCHIVE_FAILED",
    "ArchiveNeedsUser": "ARCHIVE_NEEDS_USER",
    "ArchiveCanceled": "ARCHIVE_CANCELED",
}
_ARCHIVE_USER_FAILURE_PREFIXES = (
    "not enough free space",
    "archive would extract to",
    "archive password",
    "encrypted archive",
)

_DEFAULT_MAX_CONCURRENT = 6
_MULTIPART_PART1_RELEASED_STATES = {"downloading", "verifying", "postprocessing", "completed"}
_MULTIPART_PROBE_STAGGER_SECONDS = 0.5
_MULTIPART_PROBE_STAGGER_COLD_MULTIPLIER = 2.4
_MULTIPART_PROBE_STAGGER_JITTER_RATIO = 0.125


def _redact_diagnostic(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): (
                "[redacted]"
                if any(part in str(key).lower() for part in _DIAGNOSTIC_SECRET_KEYS)
                and not (str(key).lower().endswith("_count") and isinstance(item, int))  # how many, not which
                else _redact_diagnostic(item)
            )
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_redact_diagnostic(item) for item in value]
    if isinstance(value, str):
        if value.startswith(("http://", "https://")):
            parsed = urlsplit(value)
            return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"
        return value[:1000]
    return value


def _normalize_input_url(value: Any) -> str:
    url = str(value or "").strip()
    if url.lower().startswith(("thunder://", "flashget://", "qqdl://")):
        from .link_unwrap import unwrap_link
        unwrapped = unwrap_link(url)
        if not unwrapped:
            raise ValueError("invalid or disallowed wrapped download URL")
        url = unwrapped
    if url.startswith("//"):
        url = "https:" + url
    elif "://" not in url:
        url = "https://" + url
    parsed = urlsplit(url)
    if parsed.scheme.lower() not in {"http", "https", "ftp"} or not parsed.hostname:
        raise ValueError("download URL must include a valid HTTP, HTTPS, or FTP host")
    if parsed.username or parsed.password:
        raise ValueError("URL credentials must use a credential reference")
    return strip_tracking_params(url)


class _NotifyingEvent(threading.Event):
    """threading.Event that notifies registered listeners immediately on set()."""

    def __init__(self, on_set: Callable[[], None]) -> None:
        super().__init__()
        self._on_set = on_set

    def set(self) -> None:
        super().set()
        self._on_set()


class _TaskControl:
    def __init__(self) -> None:
        self._listeners_lock = threading.Lock()
        self._listeners: list[Callable[[], None]] = []
        self.pause: threading.Event = _NotifyingEvent(self._notify)
        self.cancel: threading.Event = _NotifyingEvent(self._notify)
        self.pause_reason: str | None = None
        # Whether the route's VPN app was off when this attempt started (vpn_guard).
        self.vpn_off: bool | None = None

    def pause_for(self, reason: str) -> str:
        """Pause and keep the reason. The first one wins: a later stop does not explain this pause."""
        if self.pause_reason is None or not self.pause.is_set():
            self.pause_reason = reason
        self.pause.set()
        return self.pause_reason

    def _notify(self) -> None:
        with self._listeners_lock:
            callbacks = list(self._listeners)
        for cb in callbacks:
            try:
                cb()
            except Exception:
                pass

    def register_wakeup(self, callback: Callable[[], None]) -> Callable[[], None]:
        with self._listeners_lock:
            self._listeners.append(callback)
        if self.pause.is_set() or self.cancel.is_set():
            try:
                callback()
            except Exception:
                pass

        def _unregister() -> None:
            with self._listeners_lock:
                try:
                    self._listeners.remove(callback)
                except ValueError:
                    pass

        return _unregister

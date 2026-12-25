"""TTL-backed per-host capability memory for Explore and browser rendering.

Remembers which rendering tier/engine actually succeeded for a host (e.g.
``static``, ``clearcote``, or ``camoufox``) so subsequent links on the same
host skip known-blocked tiers instead of wasting 5-15s repeating them.

Every shortcut and invalidation is explicit and logged by callers.
"""

from __future__ import annotations

import threading
import time
import urllib.parse
from dataclasses import dataclass
from typing import Optional

DEFAULT_CAPABILITY_TTL_SECONDS = 1800.0  # 30 minutes


def _host_key(url_or_host: str) -> str:
    raw = (url_or_host or "").strip().lower()
    if not raw:
        return ""
    if "://" in raw:
        parsed = urllib.parse.urlsplit(raw)
        host = (parsed.hostname or "").lower()
        if host in {"127.0.0.1", "localhost", "::1"} and parsed.port:
            return f"{host}:{parsed.port}"
    else:
        host = raw.split("/", 1)[0].split(":", 1)[0].lower()
    if host.startswith("www.") and host.count(".") >= 2:
        host = host[4:]
    return host


@dataclass(frozen=True)
class HostCapability:
    host: str
    preferred_engine: str  # "static" | "clearcote" | "camoufox"
    requires_headless: bool
    updated_at: float
    last_gate: Optional[str] = None


class HostCapabilityCache:
    """Thread-safe in-memory TTL cache of winning Explore engines per host."""

    def __init__(self, ttl_seconds: float = DEFAULT_CAPABILITY_TTL_SECONDS) -> None:
        self._ttl = max(1.0, float(ttl_seconds))
        self._lock = threading.Lock()
        self._entries: dict[str, HostCapability] = {}

    def get(self, url_or_host: str) -> Optional[HostCapability]:
        key = _host_key(url_or_host)
        if not key:
            return None
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if (now - entry.updated_at) > self._ttl:
                self._entries.pop(key, None)
                return None
            return entry

    def remember(
        self,
        url_or_host: str,
        *,
        preferred_engine: str,
        requires_headless: bool,
        last_gate: Optional[str] = None,
    ) -> Optional[HostCapability]:
        key = _host_key(url_or_host)
        if not key:
            return None
        entry = HostCapability(
            host=key,
            preferred_engine=preferred_engine,
            requires_headless=requires_headless,
            updated_at=time.monotonic(),
            last_gate=last_gate,
        )
        with self._lock:
            self._entries[key] = entry
        return entry

    def invalidate(self, url_or_host: str) -> None:
        key = _host_key(url_or_host)
        if not key:
            return
        with self._lock:
            self._entries.pop(key, None)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


host_capability_cache = HostCapabilityCache()

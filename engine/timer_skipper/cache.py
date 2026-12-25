"""Thread-safe TTL cache tracking per-host timer enforcement outcomes."""

from __future__ import annotations

import threading
import time
import urllib.parse
from dataclasses import dataclass
from typing import Literal

HostTimerMode = Literal["client_skippable", "server_enforced"]


@dataclass
class _CacheEntry:
    mode: HostTimerMode
    expires_at: float
    hits: int = 0
    fails: int = 0
    last_reason: str = ""


def _normalize_host(url_or_host: str) -> str:
    raw = (url_or_host or "").strip().lower()
    if "://" in raw:
        raw = urllib.parse.urlsplit(raw).netloc.lower()
    if ":" in raw:
        raw = raw.split(":", 1)[0]
    if raw.startswith("www."):
        raw = raw[4:]
    return raw


class HostTimerCache:
    """Remembers whether a host's countdown is client-skippable or server-enforced."""

    DEFAULT_SKIPPABLE_TTL_S = 12 * 3600
    DEFAULT_ENFORCED_TTL_S = 48 * 3600

    def __init__(
        self,
        *,
        skippable_ttl_s: float = DEFAULT_SKIPPABLE_TTL_S,
        enforced_ttl_s: float = DEFAULT_ENFORCED_TTL_S,
    ) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, _CacheEntry] = {}
        self._skippable_ttl_s = skippable_ttl_s
        self._enforced_ttl_s = enforced_ttl_s

    def get_mode(self, url_or_host: str) -> HostTimerMode | None:
        host = _normalize_host(url_or_host)
        if not host:
            return None
        now = time.monotonic()
        with self._lock:
            entry = self._entries.get(host)
            if entry is None:
                return None
            if now >= entry.expires_at:
                del self._entries[host]
                return None
            return entry.mode

    def record_success(self, url_or_host: str, reason: str = "unlocked") -> None:
        host = _normalize_host(url_or_host)
        if not host:
            return
        now = time.monotonic()
        with self._lock:
            prev = self._entries.get(host)
            # Never downgrade an active server_enforced entry on a single fluke.
            if prev and prev.mode == "server_enforced" and now < prev.expires_at:
                return
            hits = (prev.hits + 1) if prev else 1
            fails = prev.fails if prev else 0
            self._entries[host] = _CacheEntry(
                mode="client_skippable",
                expires_at=now + self._skippable_ttl_s,
                hits=hits,
                fails=fails,
                last_reason=reason,
            )

    def record_rejection(self, url_or_host: str, reason: str = "server_rejected") -> None:
        host = _normalize_host(url_or_host)
        if not host:
            return
        now = time.monotonic()
        with self._lock:
            prev = self._entries.get(host)
            hits = prev.hits if prev else 0
            fails = (prev.fails + 1) if prev else 1
            self._entries[host] = _CacheEntry(
                mode="server_enforced",
                expires_at=now + self._enforced_ttl_s,
                hits=hits,
                fails=fails,
                last_reason=reason,
            )

    def stats(self, url_or_host: str) -> dict[str, object] | None:
        host = _normalize_host(url_or_host)
        with self._lock:
            entry = self._entries.get(host)
            if entry is None:
                return None
            return {
                "host": host,
                "mode": entry.mode,
                "hits": entry.hits,
                "fails": entry.fails,
                "last_reason": entry.last_reason,
                "remaining_s": max(0.0, entry.expires_at - time.monotonic()),
            }

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()

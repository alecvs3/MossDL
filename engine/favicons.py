"""Per-host favicon cache.

A site's icon is fetched once, from the site itself (its declared
``<link rel=icon>`` when a crawl saw one, else ``/favicon.ico``), and kept on
disk. Misses are remembered too, so an icon-less host is not re-fetched on
every render. No third-party favicon services are contacted.
"""

from __future__ import annotations

import base64
import ipaddress
import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .telemetry import telemetry_bus

MAX_BYTES = 256 * 1024
MISS_TTL_SECONDS = 3 * 24 * 3600
FETCH_TIMEOUT = 2.0
PER_HOST_BUDGET = 4.0
GET_MANY_WAIT_SECONDS = 1.5
MEM_CACHE_MAX = 512
_HOST_RE = re.compile(r"^[a-z0-9.-]+$")
# Magic bytes → MIME, so a login page served as /favicon.ico is not cached as an icon.
_SIGNATURES = (
    (b"\x00\x00\x01\x00", "image/x-icon"),
    (b"\x89PNG", "image/png"),
    (b"GIF8", "image/gif"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"RIFF", "image/webp"),
)


def normalize_host(value: str) -> str | None:
    """Host from a host name or URL, lowercased, without ``www.``.

    Returns ``None`` for IP literals (e.g. ``127.0.0.1``, ``0.0.0.1``) and
    single-label hosts so favicon fetches never stall on loopback or invalid IPs.
    """
    value = (value or "").strip().lower()
    if "://" in value:
        value = urlsplit(value).hostname or ""
    value = value.split("/")[0].split(":")[0]
    if value.startswith("www."):
        value = value[4:]
    if not value or not _HOST_RE.match(value) or "." not in value:
        return None
    try:
        ipaddress.ip_address(value)
        return None
    except ValueError:
        return value


def _sniff(data: bytes, declared: str | None) -> str | None:
    for magic, mime in _SIGNATURES:
        if data.startswith(magic):
            return mime
    head = data[:256].lstrip().lower()
    if head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in data[:1024].lower()):
        return "image/svg+xml"
    if declared and declared.startswith("image/") and not head.startswith(b"<"):
        return declared
    return None


class FaviconCache:
    def __init__(self, directory: Path) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self._hints: dict[str, str] = {}
        self._lock = threading.Lock()
        self._mem: dict[str, tuple[float, str | None]] = {}
        self._inflight: dict[str, threading.Event] = {}
        self._pool = ThreadPoolExecutor(max_workers=6, thread_name_prefix="favicon")

    def remember_hint(self, page_url: str, icon_url: str | None) -> None:
        """Called when a crawl sees a page's declared icon."""
        host = normalize_host(page_url)
        if host and icon_url and icon_url.startswith(("http://", "https://")):
            with self._lock:
                self._hints.setdefault(host, icon_url)

    def _paths(self, host: str) -> tuple[Path, Path]:
        return self.directory / f"{host}.bin", self.directory / f"{host}.json"

    @staticmethod
    def _encode(result: dict[str, Any]) -> str | None:
        if result.get("mime") and result.get("data"):
            return f"data:{result['mime']};base64,{base64.b64encode(result['data']).decode()}"
        return None

    def _remember_mem(self, host: str, data_url: str | None, checked_at: float) -> None:
        with self._lock:
            if host in self._mem:
                self._mem.pop(host, None)
            elif len(self._mem) >= MEM_CACHE_MAX:
                oldest = next(iter(self._mem))
                self._mem.pop(oldest, None)
            self._mem[host] = (checked_at, data_url)

    def _cached_url(self, host: str) -> tuple[bool, str | None]:
        """Return ``(hit, data_url_or_none)`` from memory or disk without network I/O."""
        now = time.time()
        with self._lock:
            mem = self._mem.get(host)
        if mem is not None:
            checked_at, data_url = mem
            if data_url is not None or (now - checked_at) < MISS_TTL_SECONDS:
                return True, data_url
            with self._lock:
                self._mem.pop(host, None)
        data_path, meta_path = self._paths(host)
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False, None
        checked_at = float(meta.get("checked_at", 0))
        if meta.get("mime") and data_path.exists():
            try:
                data_url = self._encode({"mime": meta["mime"], "data": data_path.read_bytes()})
            except OSError:
                return False, None
            self._remember_mem(host, data_url, checked_at or now)
            return True, data_url
        if now - checked_at < MISS_TTL_SECONDS:
            self._remember_mem(host, None, checked_at)
            return True, None
        return False, None

    def _cached(self, host: str) -> dict[str, Any] | None:
        data_path, meta_path = self._paths(host)
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if meta.get("mime") and data_path.exists():
            return {"mime": meta["mime"], "data": data_path.read_bytes()}
        if time.time() - float(meta.get("checked_at", 0)) < MISS_TTL_SECONDS:
            return {"mime": None, "data": b""}
        return None

    def _candidates(self, host: str) -> list[str]:
        urls = []
        with self._lock:
            hint = self._hints.get(host)
        if hint:
            urls.append(hint)
        labels = host.split(".")
        if not all(labels) or len(labels[-1]) < 2 or not labels[-1][0].isalpha():
            return urls  # an IP address or dotted text such as "1.1m" has no site icon
        # sub.example.co → example.co: CDNs and mirrors rarely carry their own icon.
        for i in range(len(labels) - 1):
            urls.append(f"https://{'.'.join(labels[i:])}/favicon.ico")
            if len(labels) - i <= 2:
                break
        return urls

    def _fetch(self, host: str) -> dict[str, Any]:
        from . import http_client

        tried: list[str] = []
        deadline = time.monotonic() + PER_HOST_BUDGET
        for url in self._candidates(host):
            remaining = deadline - time.monotonic()
            if remaining <= 0.05:
                tried.append(f"{url}: host budget exhausted")
                break
            req_timeout = min(FETCH_TIMEOUT, remaining)
            try:
                resp = http_client.request("GET", url, timeout=req_timeout, headers={"Accept": "image/*,*/*;q=0.5"})
                data = resp.read(MAX_BYTES + 1) if resp.status < 400 else b""
                declared = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower() or None
            except Exception as exc:  # network errors are expected here; logged and the next candidate tried
                tried.append(f"{url}: {type(exc).__name__}")
                continue
            mime = _sniff(data, declared) if data and len(data) <= MAX_BYTES else None
            if mime:
                return {"mime": mime, "data": data}
            tried.append(f"{url}: {'too large' if len(data) > MAX_BYTES else 'not an image'} (HTTP {resp.status})")
        telemetry_bus.record(level="DEBUG", subsystem="engine:favicons", tier="engine",
                             message=f"no favicon for {host}", context={"host": host, "tried": tried})
        return {"mime": None, "data": b""}

    def _store(self, host: str, result: dict[str, Any]) -> None:
        now = time.time()
        data_url = self._encode(result)
        self._remember_mem(host, data_url, now)
        data_path, meta_path = self._paths(host)
        try:
            if result["mime"]:
                data_path.write_bytes(result["data"])
            meta_path.write_text(json.dumps({"mime": result["mime"], "checked_at": now}), encoding="utf-8")
        except OSError as exc:
            telemetry_bus.record(level="WARNING", subsystem="engine:favicons", tier="engine",
                                 message="could not write favicon cache", context={"host": host, "error": str(exc)})

    def _fetch_and_store(self, host: str, done: threading.Event) -> None:
        try:
            result = self._fetch(host)
            self._store(host, result)
        except Exception as exc:
            telemetry_bus.record(level="WARNING", subsystem="engine:favicons", tier="engine",
                                 message=f"[FAVICON_FETCH_ERROR] {host}: {type(exc).__name__}",
                                 context={"host": host, "error": str(exc)})
            self._store(host, {"mime": None, "data": b""})
        finally:
            with self._lock:
                self._inflight.pop(host, None)
            done.set()

    def _ensure_started(self, host: str) -> threading.Event:
        now = time.time()
        with self._lock:
            mem = self._mem.get(host)
            if mem is not None:
                checked_at, data_url = mem
                if data_url is not None or (now - checked_at) < MISS_TTL_SECONDS:
                    already_done = threading.Event()
                    already_done.set()
                    return already_done
            waiter = self._inflight.get(host)
            if waiter is not None:
                return waiter
            waiter = self._inflight[host] = threading.Event()
        self._pool.submit(self._fetch_and_store, host, waiter)
        return waiter

    def _resolve(self, host: str) -> dict[str, Any]:
        cached = self._cached(host)
        if cached is not None:
            return cached
        waiter = self._ensure_started(host)
        waiter.wait(PER_HOST_BUDGET + 1.0)
        return self._cached(host) or {"mime": None, "data": b""}

    def get_many_with_pending(self, hosts: list[str], *, wait_seconds: float = GET_MANY_WAIT_SECONDS) -> tuple[dict[str, str | None], list[str]]:
        """Returns ``({host: data URL or None}, pending_hosts)`` within a shared wait budget."""
        wanted = {h: normalize_host(h) for h in hosts[:64]}
        unique = sorted({h for h in wanted.values() if h})
        resolved: dict[str, str | None] = {}
        waiters: dict[str, threading.Event] = {}
        for host in unique:
            hit, data_url = self._cached_url(host)
            if hit:
                resolved[host] = data_url
            else:
                waiters[host] = self._ensure_started(host)
        pending_hosts: list[str] = []
        if waiters:
            deadline = time.monotonic() + max(0.0, wait_seconds)
            for host, waiter in waiters.items():
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    waiter.wait(remaining)
                hit, data_url = self._cached_url(host)
                if hit:
                    resolved[host] = data_url
                else:
                    resolved[host] = None
                    pending_hosts.append(host)
            if pending_hosts:
                telemetry_bus.record(
                    level="DEBUG",
                    subsystem="engine:favicons",
                    tier="engine",
                    message=f"[FAVICON_DEFERRED] {len(pending_hosts)} host(s) still fetching past {wait_seconds:.1f}s budget",
                    context={"pending": pending_hosts, "wait_seconds": wait_seconds},
                )
        out: dict[str, str | None] = {}
        for original, host in wanted.items():
            out[original] = resolved.get(host) if host else None
        return out, pending_hosts

    def get_many(self, hosts: list[str]) -> dict[str, str | None]:
        """Returns ``{host: data URL or None}`` for each requested host."""
        return self.get_many_with_pending(hosts)[0]

"""Bounded, fair per-host bulkhead solver scheduler for parked tasks.

A challenged task gives up its transfer slot at once and waits here as
`parked`; at most `limit` automatic solves run together, with per-host
bulkheading and round-robin rotation across hosts so a storm of slow or
hanging captchas on Host A can never head-of-line block Host B.
"""
from __future__ import annotations

import asyncio
from collections import deque
import time
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

from . import challenge_lifecycle as lifecycle
from .telemetry import telemetry_bus


def _challenge_host(challenge: Any) -> str:
    params = getattr(challenge, "params", None) or {}
    host = str(params.get("host") or params.get("origin_host") or "").strip().lower()
    if host:
        return host
    url = str(params.get("page_url") or params.get("url") or "").strip()
    if url:
        parsed = (urlsplit(url).hostname or "").strip().lower()
        if parsed:
            return parsed
    provider = str(getattr(challenge, "provider", "") or "").strip().lower()
    return provider or "default"


class ChallengeScheduler:
    def __init__(self, limit: int = 2, *, per_host_limit: int | None = None) -> None:
        self.limit = max(1, int(limit))
        # When multiple global lanes exist, reserve at least one bulkhead lane
        # so a single host cannot saturate every slot and starve other hosts.
        default_per_host = max(1, self.limit - 1) if self.limit >= 2 else 1
        self.per_host_limit = max(1, min(self.limit, int(per_host_limit))) if per_host_limit is not None else default_per_host
        self._cond: asyncio.Condition | None = None
        self._cond_loop: asyncio.AbstractEventLoop | None = None
        self._running_by_host: dict[str, int] = {}
        self._wait_queues: dict[str, deque[asyncio.Future[None]]] = {}
        self._host_order: deque[str] = deque()
        self.waiting = 0
        self.running = 0

    def _condition(self) -> asyncio.Condition:
        loop = asyncio.get_running_loop()
        if self._cond is None or self._cond_loop is not loop:
            self._cond = asyncio.Condition()
            self._cond_loop = loop
        return self._cond

    def _can_admit(self, host: str) -> bool:
        if self.running >= self.limit:
            return False
        # Unscoped challenges (no host/provider metadata) share the full pool
        # FIFO; named hosts are capped at per_host_limit so a slow storm on
        # Host A can never head-of-line block Host B.
        if host == "default":
            return True
        host_active = self._running_by_host.get(host, 0)
        return host_active < self.per_host_limit

    def _dispatch_next_waiter(self) -> None:
        """Wake eligible waiters in round-robin order across hosts."""
        if self.running >= self.limit or not self._host_order:
            return
        checked = 0
        total_hosts = len(self._host_order)
        while self.running < self.limit and self._host_order and checked < total_hosts:
            host = self._host_order.popleft()
            q = self._wait_queues.get(host)
            while q and q[0].done():
                q.popleft()
            if not q:
                self._wait_queues.pop(host, None)
                checked += 1
                continue
            if self._can_admit(host):
                waiter = q.popleft()
                if q:
                    self._host_order.append(host)
                else:
                    self._wait_queues.pop(host, None)
                self.running += 1
                self._running_by_host[host] = self._running_by_host.get(host, 0) + 1
                waiter.set_result(None)
                checked = 0
                total_hosts = len(self._host_order)
            else:
                self._host_order.append(host)
                checked += 1

    async def _acquire(self, host: str) -> None:
        cond = self._condition()
        loop = asyncio.get_running_loop()
        waiter: asyncio.Future[None] | None = None
        async with cond:
            if self._can_admit(host) and not self._wait_queues.get(host):
                self.running += 1
                self._running_by_host[host] = self._running_by_host.get(host, 0) + 1
                return
            waiter = loop.create_future()
            q = self._wait_queues.get(host)
            if q is None:
                q = deque()
                self._wait_queues[host] = q
                self._host_order.append(host)
            q.append(waiter)
        try:
            await waiter
        except BaseException:
            async with cond:
                if waiter.done() and not waiter.cancelled():
                    # Slot was granted right as we were cancelled; release it cleanly.
                    self._release_locked(host)
                else:
                    q = self._wait_queues.get(host)
                    if q:
                        try:
                            q.remove(waiter)
                        except ValueError:
                            pass
                        if not q:
                            self._wait_queues.pop(host, None)
                            try:
                                self._host_order.remove(host)
                            except ValueError:
                                pass
            raise

    def _release_locked(self, host: str) -> None:
        self.running = max(0, self.running - 1)
        remaining = self._running_by_host.get(host, 0) - 1
        if remaining <= 0:
            self._running_by_host.pop(host, None)
        else:
            self._running_by_host[host] = remaining
        self._dispatch_next_waiter()

    async def run(self, challenge: Any, work: Callable[[], Awaitable[Any]]) -> Any:
        lifecycle.advance(challenge, lifecycle.PARKED, "waiting for a solver slot")
        host = _challenge_host(challenge)
        queued_at = time.monotonic()
        self.waiting += 1
        started = False
        try:
            await self._acquire(host)
            self.waiting -= 1
            started = True
            telemetry_bus.record(level="INFO", subsystem="engine:captcha",
                                 message=f"[CHALLENGE_SLOT] {challenge.id} started after {time.monotonic() - queued_at:.1f}s",
                                 context={"challenge_id": challenge.id, "host": host,
                                          "waited_seconds": round(time.monotonic() - queued_at, 2),
                                          "running": self.running, "waiting": self.waiting}, tier="engine")
            try:
                return await work()
            finally:
                async with self._condition():
                    self._release_locked(host)
        finally:
            if not started:
                self.waiting -= 1  # cancelled while still waiting for a slot

"""Deterministic virtual clock and zero-wall-clock-sleep async scheduler."""
from __future__ import annotations

import asyncio
import heapq
from contextlib import contextmanager
from typing import Any, Iterator


class VirtualClock:
    """Deterministic monotonic + epoch clock with discrete-event async sleep.

    No real wall-clock sleeping ever occurs. Advancing time or awaiting
    ``sleep()`` steps directly to the next scheduled wakeup timestamp.
    """

    def __init__(self, start_epoch: float = 1_700_000_000.0, start_mono: float = 1000.0) -> None:
        self._epoch = float(start_epoch)
        self._mono = float(start_mono)
        self._seq = 0
        self._waiters: list[tuple[float, int, asyncio.Future[None]]] = []

    def time(self) -> float:
        return self._epoch

    def monotonic(self) -> float:
        return self._mono

    def time_ns(self) -> int:
        return int(self._epoch * 1_000_000_000)

    def advance(self, seconds: float) -> float:
        delta = max(0.0, float(seconds))
        self._epoch += delta
        self._mono += delta
        self._flush_ready()
        return self._mono

    def _flush_ready(self) -> None:
        while self._waiters and self._waiters[0][0] <= self._mono:
            _due, _seq, fut = heapq.heappop(self._waiters)
            if not fut.done():
                fut.set_result(None)

    def pending_count(self) -> int:
        return sum(1 for _, _, fut in self._waiters if not fut.done())

    def next_deadline(self) -> float | None:
        while self._waiters and self._waiters[0][2].done():
            heapq.heappop(self._waiters)
        return self._waiters[0][0] if self._waiters else None

    def step_to_next(self) -> float | None:
        due = self.next_deadline()
        if due is None:
            return None
        if due > self._mono:
            self.advance(due - self._mono)
        else:
            self._flush_ready()
        return self._mono

    async def sleep(self, delay: float) -> None:
        wait = max(0.0, float(delay))
        if wait <= 0.0:
            await asyncio.sleep(0)
            return
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[None] = loop.create_future()
        self._seq += 1
        heapq.heappush(self._waiters, (self._mono + wait, self._seq, fut))
        await fut

    async def run_until_complete(self, coro: Any, *, max_steps: int = 50_000) -> Any:
        """Drive ``coro`` to completion, stepping virtual time whenever all tasks block on ``sleep``."""
        task = asyncio.create_task(coro)
        steps = 0
        while not task.done():
            # Let all currently runnable coroutines make progress before advancing time.
            for _ in range(16):
                await asyncio.sleep(0)
                if task.done():
                    break
            if task.done():
                break
            due = self.step_to_next()
            if due is None:
                # One extra yield in case a callback just resolved.
                await asyncio.sleep(0)
                if not task.done() and self.next_deadline() is None:
                    raise RuntimeError("VirtualClock deadlock: coroutine pending with no scheduled wakeups")
            steps += 1
            if steps > max_steps:
                task.cancel()
                raise RuntimeError(f"VirtualClock exceeded max_steps={max_steps}")
        return await task

    @contextmanager
    def patch_time(self, *modules: Any) -> Iterator["VirtualClock"]:
        """Temporarily replace ``time.time``, ``time.monotonic``, and ``time.time_ns`` on modules."""
        import time as stdlib_time

        targets = modules or (stdlib_time,)
        saved: list[tuple[Any, str, Any]] = []
        for mod in targets:
            time_obj = getattr(mod, "time", None)
            if time_obj is stdlib_time:
                time_obj = mod.time
            elif mod is stdlib_time:
                time_obj = stdlib_time
            else:
                continue
            for attr, fn in (
                ("time", self.time),
                ("monotonic", self.monotonic),
                ("time_ns", self.time_ns),
            ):
                if hasattr(time_obj, attr):
                    saved.append((time_obj, attr, getattr(time_obj, attr)))
                    setattr(time_obj, attr, fn)
        try:
            yield self
        finally:
            for obj, attr, orig in reversed(saved):
                setattr(obj, attr, orig)

"""Project item permit and progress callbacks onto one task's download stage."""

from __future__ import annotations

import asyncio
import threading
from typing import Callable


class TransferPhases:
    """An active sibling takes precedence over any number of queued items."""

    def __init__(self, publish: Callable[[str, str | None, bool], None]) -> None:
        self.lock = threading.RLock()
        self._publish = publish
        self._items: dict[int, tuple[str, str | None]] = {}
        self._visible = ("waiting_slot", "scheduler")
        self._admitted = False

    def set(self, index: int, phase: str, reason: str | None = None) -> None:
        with self.lock:
            if phase == "done":
                self._items.pop(index, None)
            else:
                self._items[index] = (phase, reason)
            current = max(
                self._items.values(),
                key=lambda state: {"waiting_slot": 0, "connecting": 1, "transferring": 2}[state[0]],
                default=("waiting_slot", "scheduler"),
            )
            if current != self._visible:
                first = not self._admitted and phase == "connecting"
                self._admitted |= first
                self._visible = current
                self._publish(*current, first)


class ItemProgress:
    """Keep admission paired with the same callback across URL refresh and retries."""

    def __init__(self, phases: TransferPhases, index: int, progress: Callable[[int, int], None],
                 on_start: Callable[[], None]) -> None:
        self.phases = phases
        self.index = index
        self._progress = progress
        self._on_start = on_start
        self._started = False
        self._moving = False
        self._pending: asyncio.Handle | None = None

    def waiting(self, reason: str) -> None:
        # Only publish a wait if the gate actually yields to the event loop.
        if self._pending:
            self._pending.cancel()
        self._pending = asyncio.get_running_loop().call_soon(
            self.phases.set, self.index, "waiting_slot", reason)

    def admit(self) -> None:
        if self._pending:
            self._pending.cancel()
        with self.phases.lock:
            if not self._started:
                self._on_start()
                self._started = True
            self._moving = False
            self.phases.set(self.index, "connecting")

    def __call__(self, count: int) -> None:
        with self.phases.lock:
            if not self._moving and count > 0:
                self._moving = True
                self.phases.set(self.index, "transferring")
            self._progress(self.index, count)

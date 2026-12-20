"""FIFO admission for engine-loop limits that can change while tasks wait."""

import asyncio
from collections import deque
from collections.abc import Callable


class AdmissionQueue:
    def __init__(self) -> None:
        self._queue: deque[asyncio.Event] = deque()

    def wake_head(self) -> None:
        if self._queue:
            self._queue[0].set()

    async def wait_for(self, available: Callable[[], bool]) -> None:
        """Claim capacity immediately after this returns, without another await.

        All queue operations run on the owning event loop. A wake only requests
        a capacity check, so a resize or breaker trip can still narrow the gate.
        """
        if not self._queue and available():
            return
        ticket = asyncio.Event()
        self._queue.append(ticket)
        try:
            while True:
                await ticket.wait()
                ticket.clear()
                if available():
                    return
        finally:
            if self._queue[0] is ticket:
                self._queue.popleft()
                # Fill newly opened slots, or pass on a cancelled head's wake.
                self.wake_head()
            else:
                self._queue.remove(ticket)

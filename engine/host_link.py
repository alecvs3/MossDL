"""Calls from this engine to the app that started it, over the same stdin and stdout.

The app owns what both sides share, such as the WireGuard tunnels. stdin is read by a
thread that starts before the engine does, so a call made while the engine is still
starting gets its answer.
"""
from __future__ import annotations

import itertools
import json
import os
import queue
import sys
import threading
from typing import Any, Iterator

_REPLY = '{"host_reply"'


class HostUnavailable(RuntimeError):
    """The app did not answer, or there is none."""


class HostLink:
    def __init__(self, lines: Any, output: Any) -> None:
        self._output = output
        self.write_lock = threading.Lock()
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self._waiting: dict[str, queue.Queue[dict[str, Any] | None]] = {}
        self._closed = False
        self._requests: queue.Queue[str | None] = queue.Queue()
        threading.Thread(target=self._read, args=(lines,), daemon=True, name="engine-stdin").start()

    def _read(self, lines: Any) -> None:
        try:
            for line in lines:
                if line.startswith(_REPLY):
                    reply = json.loads(line)
                    with self._lock:
                        inbox = self._waiting.pop(str(reply["host_reply"]), None)
                    if inbox is not None:
                        inbox.put(reply["outcome"])
                else:
                    self._requests.put(line)
        finally:
            with self._lock:
                self._closed = True
                waiting, self._waiting = self._waiting, {}
            for inbox in waiting.values():
                inbox.put(None)
            self._requests.put(None)

    def requests(self) -> Iterator[str]:
        """What the app asks of the engine, until it closes the pipe."""
        return iter(self._requests.get, None)

    def call(self, method: str, params: dict[str, Any], timeout: float) -> Any:
        inbox: queue.Queue[dict[str, Any] | None] = queue.Queue()
        ident = f"py-{next(self._ids)}"
        with self._lock:
            if self._closed:
                raise HostUnavailable("MossDL is closing")
            self._waiting[ident] = inbox
        try:
            with self.write_lock:
                self._output.write(json.dumps({"host_call": ident, "method": method, "params": params}) + "\n")
                self._output.flush()
            outcome = inbox.get(timeout=timeout)
        except queue.Empty:
            raise HostUnavailable(f"MossDL did not answer {method} within {timeout:.0f}s") from None
        finally:
            with self._lock:
                self._waiting.pop(ident, None)
        if outcome is None:
            raise HostUnavailable("MossDL is closing")
        if "error" in outcome:
            raise RuntimeError(str(outcome["error"]))
        return outcome.get("result")


_link: HostLink | None = None


def managed() -> bool:
    return os.environ.get("TRANSFER_MANAGED_BY_RUST_CONTROL_PLANE") == "1"


def open_stdio() -> HostLink:
    """Take over stdin and stdout. Call once, before the engine is made."""
    global _link
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    # Its own reader: Python cannot exit cleanly while another thread waits inside sys.stdin.
    lines = open(sys.stdin.fileno(), encoding="utf-8", errors="replace", closefd=False)
    _link = HostLink(lines, sys.stdout)
    return _link


def call(method: str, params: dict[str, Any], timeout: float) -> Any:
    if _link is None:
        raise HostUnavailable("this engine is not connected to MossDL")
    return _link.call(method, params, timeout)

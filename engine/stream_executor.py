"""Thread pool for curl_cffi streaming requests that cannot deadlock the caller.

curl_cffi adds a cleanup callback to the streaming task, and that callback waits
for an event the calling thread sets afterwards. `Future.add_done_callback` runs
a callback inline when the task is already done, so a small, fast response made
the caller wait for itself forever.
"""
from __future__ import annotations

import threading
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any, Callable


class _DeferredCallbacks:
    """A Future view whose done-callbacks never run on the registering thread."""

    def __init__(self, future: Future) -> None:
        self._future = future

    def add_done_callback(self, callback: Callable[[Future], Any]) -> None:
        caller = threading.get_ident()

        def run(done: Future) -> None:
            if threading.get_ident() == caller:
                threading.Thread(target=callback, args=(done,), name="curl-stream-cleanup", daemon=True).start()
            else:
                callback(done)

        self._future.add_done_callback(run)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._future, name)


class StreamExecutor(ThreadPoolExecutor):
    def submit(self, fn, /, *args, **kwargs):
        return _DeferredCallbacks(super().submit(fn, *args, **kwargs))

"""Keeps a name lookup to reading: no browser, no CAPTCHA and no waiting out a countdown."""
from __future__ import annotations

import sys
from contextlib import contextmanager
from types import ModuleType
from typing import Any, Iterator

from .errors import ProviderUnavailable


class LookupRefused(ProviderUnavailable):
    """A plugin tried to do more than read a page or an API while only its file's name was wanted."""


class _Refuses:
    def __init__(self, what: str) -> None:
        self._what = what

    def __getattr__(self, name: str) -> Any:
        raise LookupRefused(f"a name lookup may not use {self._what}")

    def __call__(self, *_args: Any, **_kwargs: Any) -> Any:
        raise LookupRefused(f"a name lookup may not use {self._what}")


@contextmanager
def lookup_only() -> Iterator[None]:
    """For a plugin worker, which runs one call at a time."""
    from .timer_scheduler import timer_scheduler
    name = "engine.browser_solver"
    before, stand_in = sys.modules.get(name), ModuleType(name)
    stand_in.solver_daemon = _Refuses("the browser solver")  # type: ignore[attr-defined]
    sys.modules[name] = stand_in
    timer_scheduler.wait_for_sync = _Refuses("a countdown")  # type: ignore[method-assign]
    try:
        yield
    finally:
        del timer_scheduler.wait_for_sync  # the class's own method shows again
        if before is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = before

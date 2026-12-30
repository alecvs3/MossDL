"""Downloads the Rust orchestrator gave to this engine (`_rust_handed_off`).

With `MOSSDL_SCHEDULER_OWNER=rust` the queue is Rust's, and this engine starts nothing by itself.
A download Rust hands over is the exception: it is queued, retried and stopped here until it ends.
"""
from __future__ import annotations

from typing import Any

from .errors import is_rust_lease

_ENDED = frozenset({"paused", "completed", "failed", "canceled"})


def rust_schedules(service: Any) -> bool:
    return getattr(service, "_scheduler_owner", "python") == "rust"


def _ids(service: Any) -> set[str]:
    return service.__dict__.setdefault("_rust_handed", set())


def take(service: Any, task_id: str) -> None:
    _ids(service).add(task_id)


def runs_here(service: Any, task_id: str) -> bool:
    return task_id in _ids(service)


def ended(service: Any, task: Any) -> None:
    """Called on every state change: a stopped or finished download is Rust's again."""
    if task.state in _ENDED:
        _ids(service).discard(task.id)


def belongs_to_rust(service: Any, task: Any, params: dict[str, Any] | None = None) -> bool:
    """This engine must not start the download."""
    if is_rust_lease(task.lease_id):
        return True
    return rust_schedules(service) and not (params or {}).get("_rust_handed_off") and not runs_here(service, task.id)


def share_pause(service: Any) -> None:
    """Pause all is written by whichever side the user asked; this engine may have been running."""
    if getattr(service, "_scheduler_owner", "python") in {"rust", "hybrid"}:
        service._engine_paused = bool(service.store.get_setting("engine_paused", False))

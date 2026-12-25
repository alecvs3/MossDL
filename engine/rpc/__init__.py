"""Domain-partitioned RPC dispatch for EngineService."""
from __future__ import annotations

from typing import Any, Callable

from . import (
    archives_media,
    diagnostics,
    explore_capture,
    platform_workers,
    sessions_captcha,
    settings_routes,
    tasks,
)

_DOMAIN_MODULES = (
    archives_media,
    diagnostics,
    explore_capture,
    platform_workers,
    sessions_captcha,
    settings_routes,
    tasks,
)

METHOD_HANDLERS: dict[str, Callable[[Any, str, dict[str, Any]], Any]] = {}
for _mod in _DOMAIN_MODULES:
    for _method_name in _mod.METHODS:
        METHOD_HANDLERS[_method_name] = _mod.handle


def dispatch_rpc(service: Any, method: str, params: dict[str, Any] | None = None) -> Any:
    params = params or {}
    handler = METHOD_HANDLERS.get(method)
    if handler is None:
        raise KeyError(f"unknown engine method: {method}")
    return handler(service, method, params)

"""SwissTransfer plugin hooks."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_PROVIDER_PATH = Path(__file__).with_name("provider.py")
_SPEC = importlib.util.spec_from_file_location("mossdl_plugin_swisstransfer_provider", _PROVIDER_PATH)
assert _SPEC and _SPEC.loader
_PROVIDER = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_PROVIDER)


def _run(operation: str, params: dict) -> list[dict]:
    if operation == "refresh":
        item = params.get("item") or {}
        url = item.get("source_url") or params.get("url")
    else:
        url = params.get("url")
    result = getattr(_PROVIDER, operation)(url, params.get("secrets"))
    return [entry.to_dict() for entry in result]


def enumerate(params: dict) -> list[dict]:
    return _run("enumerate", params)


def resolve(params: dict) -> list[dict]:
    return _run("resolve", params)


def refresh(params: dict) -> list[dict]:
    return _run("refresh", params)

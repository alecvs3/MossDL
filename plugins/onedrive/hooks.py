"""Plugin hooks for the unified OneDrive & SharePoint provider."""

from __future__ import annotations

try:
    from .provider import OneDriveSharePointProvider
except ImportError:
    from provider import OneDriveSharePointProvider


def _run(operation: str, params: dict) -> list[dict]:
    method = getattr(OneDriveSharePointProvider, operation)
    if operation == "refresh":
        item = params.get("item") or {}
        url = item.get("source_url") or params.get("url")
    else:
        url = params.get("url")
    return [resolved.to_dict() for resolved in method(url, params.get("secrets"))]


def enumerate(params: dict) -> list[dict]:
    return _run("enumerate", params)


def resolve(params: dict) -> list[dict]:
    return _run("resolve", params)


def refresh(params: dict) -> list[dict]:
    return _run("refresh", params)

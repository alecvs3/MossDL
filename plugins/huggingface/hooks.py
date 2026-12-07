"""Hugging Face plugin hooks for MossDL."""
from __future__ import annotations

try:
    from . import provider
except ImportError:
    import provider  # type: ignore[no-redef]


def enumerate(params):
    items = provider.enumerate(params.get("url"), params.get("secrets"))
    return [item.to_dict() for item in items]


def resolve(params):
    items = provider.resolve(params.get("url"), params.get("secrets"))
    return [item.to_dict() for item in items]


def refresh(params):
    item = params.get("item") or {}
    return resolve({
        "url": item.get("source_url") or params.get("url"),
        "secrets": params.get("secrets"),
    })

"""MegaUp plugin entry points; the flow lives in engine/providers/megaup.py."""

from engine.providers import megaup


def enumerate(params):
    return [item.to_dict() for item in megaup.enumerate(params["url"], params.get("secrets"))]


def resolve(params):
    return [item.to_dict() for item in megaup.resolve(params["url"], params.get("secrets"))]


def refresh(params):
    item = params.get("item") or {}
    return resolve({"url": item.get("source_url") or params.get("url"), "secrets": params.get("secrets")})

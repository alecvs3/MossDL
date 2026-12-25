"""AkiraBox plugin entry points; the flow lives in engine/providers/akirabox.py."""

from engine.providers import akirabox


def enumerate(params):
    return [item.to_dict() for item in akirabox.enumerate(params["url"], params.get("secrets"))]


def resolve(params):
    return [item.to_dict() for item in akirabox.resolve(params["url"], params.get("secrets"))]


def refresh(params):
    item = params.get("item") or {}
    return resolve({"url": item.get("source_url") or params.get("url"), "secrets": params.get("secrets")})

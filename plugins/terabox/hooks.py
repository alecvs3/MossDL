"""TeraBox plugin entry points for MossDL (schema_version 2)."""

from provider import enumerate as enumerate_share, resolve as resolve_share


def _run(fn, params):
    url = params.get("url")
    secrets = params.get("secrets")
    return [item.to_dict() for item in fn(url, secrets)]


def enumerate(params):
    return _run(enumerate_share, params)


def resolve(params):
    return _run(resolve_share, params)


def refresh(params):
    item = params.get("item") or {}
    secrets = dict(params.get("secrets") or {})
    if item.get("item_id") and "item_id" not in secrets:
        secrets["item_id"] = item["item_id"]
    return resolve({
        "url": item.get("source_url") or params.get("url"),
        "secrets": secrets,
    })

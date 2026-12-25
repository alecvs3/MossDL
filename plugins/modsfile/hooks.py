from engine.providers.mod_lockers import ModsfileProvider


def resolve(params):
    return [item.to_dict() for item in ModsfileProvider.resolve(params["url"], params.get("secrets"))]


def refresh(params):
    item = params.get("item") or {}
    return resolve({"url": item.get("source_url") or params.get("url"), "secrets": params.get("secrets")})


def describe(params):
    return [item.to_dict() for item in ModsfileProvider.describe(params["url"], params.get("secrets"))]

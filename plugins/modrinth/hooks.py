from engine.providers.mod_lockers import ModrinthProvider


def resolve(params):
    return [item.to_dict() for item in ModrinthProvider.resolve(params["url"], params.get("secrets"))]


def refresh(params):
    item = params.get("item") or {}
    return resolve({"url": item.get("source_url") or params.get("url"), "secrets": params.get("secrets")})

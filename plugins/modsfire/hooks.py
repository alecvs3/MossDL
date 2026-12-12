from engine.providers.mod_lockers import ModsfireProvider


def resolve(params):
    return [item.to_dict() for item in ModsfireProvider.resolve(params["url"], params.get("secrets"))]


def refresh(params):
    item = params.get("item") or {}
    return resolve({"url": item.get("source_url") or params.get("url"), "secrets": params.get("secrets")})

from engine.providers.mod_lockers import SourceForgeProvider


def resolve(params):
    return [item.to_dict() for item in SourceForgeProvider.resolve(params["url"], params.get("secrets"))]


def refresh(params):
    item = params.get("item") or {}
    return resolve({"url": item.get("source_url") or params.get("url"), "secrets": params.get("secrets")})


def describe(params):
    return [item.to_dict() for item in SourceForgeProvider.describe(params["url"], params.get("secrets"))]

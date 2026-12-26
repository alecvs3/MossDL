"""Plugin hooks for Webshare.cz."""
from __future__ import annotations

from provider import authenticate as auth_account, describe as describe_url, enumerate_items, resolve as resolve_url


def describe(params):
    return [item.to_dict() for item in describe_url(params["url"], params.get("secrets"))]


def enumerate(params):
    return [item.to_dict() for item in enumerate_items(params["url"], params.get("secrets"))]


def resolve(params):
    return [item.to_dict() for item in resolve_url(params["url"], params.get("secrets"))]


def refresh(params):
    item = params.get("item") or {}
    return resolve({
        "url": item.get("source_url") or params.get("url"),
        "secrets": params.get("secrets"),
    })


def authenticate(params):
    return auth_account(params.get("secrets"))

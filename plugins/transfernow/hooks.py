"""TransferNow plugin entry points."""

import importlib.util
import sys
from pathlib import Path


def _load_provider():
    mod_name = "_mossdl_plugin_transfernow_provider"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, Path(__file__).with_name("provider.py"))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


_PROVIDER = _load_provider()


def enumerate(params):
    items = _PROVIDER.enumerate(params.get("url") or "", params.get("secrets"))
    return [item.to_dict() for item in items]


def resolve(params):
    items = _PROVIDER.resolve(params.get("url") or "", params.get("secrets"))
    return [item.to_dict() for item in items]


def refresh(params):
    item = params.get("item") or {}
    url = item.get("source_url") or params.get("url") or ""
    items = _PROVIDER.refresh(url, params.get("secrets"))
    return [resolved.to_dict() for resolved in items]

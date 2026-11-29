"""Client adapters. Add a client by subclassing ``base.Adapter`` and registering it here."""

from __future__ import annotations

from .abdm import ABDMAdapter
from .base import Adapter, Job, JobFile, Unavailable
from .fdm import FDMAdapter
from .idm import IDMAdapter
from .jdownloader import JDownloaderAdapter
from .mister import MisterAdapter
from .mossdl import MossDLAdapter
from .motrix import Aria2RpcAdapter, MotrixAdapter
from .persepolis import PersepolisAdapter
from .xdm import XDMAdapter

REGISTRY: dict[str, type[Adapter]] = {cls.name: cls for cls in (
    MossDLAdapter, IDMAdapter, JDownloaderAdapter, FDMAdapter, ABDMAdapter, MotrixAdapter, Aria2RpcAdapter,
    MisterAdapter, XDMAdapter, PersepolisAdapter)}
# Neat DM (neatdm.py) is not registered: in smoke run 20261127-204133 the server sent
# 36-43% extra bytes and 1 of 3 trials timed out. Cause not established (it also drops
# adds sent <1 s apart). Re-register only after that is understood.


def create(name: str, options: dict | None = None) -> Adapter:
    if name not in REGISTRY:
        raise SystemExit(f"unknown client {name!r}; choose from {', '.join(REGISTRY)}")
    return REGISTRY[name](options)


__all__ = ["Adapter", "Job", "JobFile", "Unavailable", "REGISTRY", "create"]

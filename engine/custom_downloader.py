"""Retired legacy Python range-downloader compatibility stub.

The Rust ``transfer-core`` binary (``engine.rust_backend.RustTransferBackend``)
is the sole production download engine.  This module remains only as a minimal
import-compatibility shim for legacy benchmark/CLI references until those
callers are removed.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from .models import ResolvedItem
from .transfer_contracts import BackendCapabilities

RUST_CORE_UNAVAILABLE_MSG = (
    "[RUST_CORE_UNAVAILABLE] Rust transfer-core binary is unavailable; "
    "the legacy Python downloader has been retired."
)


class CustomAsyncBackend:
    """Retired legacy Python downloader stub — always reports unavailable."""

    def __init__(
        self,
        resources: Any = None,
        transport_pool: Any = None,
        storage_concurrency: Any = None,
    ) -> None:
        self.resources = resources
        self.transport_pool = transport_pool
        self.storage_concurrency = storage_concurrency

    def available(self) -> bool:
        return False

    def capabilities(self) -> BackendCapabilities:
        return BackendCapabilities(
            "custom",
            available=False,
            availability_reason=RUST_CORE_UNAVAILABLE_MSG,
        )

    async def download(
        self,
        item: ResolvedItem,
        root: str | Path,
        progress: Callable[[int], None] | None = None,
        control: Any = None,
        route_profile: dict | None = None,
    ) -> Path:
        raise RuntimeError(RUST_CORE_UNAVAILABLE_MSG)

    async def transfer(
        self,
        item: ResolvedItem,
        root: str | Path,
        progress: Callable[[int], None] | None = None,
        control: Any = None,
        route_profile: dict | None = None,
    ) -> Any:
        return await self.download(item, root, progress, control, route_profile)


__all__ = ["CustomAsyncBackend", "RUST_CORE_UNAVAILABLE_MSG"]

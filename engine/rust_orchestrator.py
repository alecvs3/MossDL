"""Thin Python IPC bridge to Rust ``transfer-core`` Orchestrator and Explore Ranker.

Keeps Rust (`src-tauri/src/transfer_core/`) as the single authoritative
control-plane brain for level-triggered reconciliation, GCRA pacing,
Gradient2/AIMD data-plane concurrency, 3-state canary circuit breaking,
JIT CONWIP lookahead, failure escalation, and pure-math Explore ranking.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from .rust_session import CoreUnavailable, session as rust_session

logger = logging.getLogger(__name__)


def _now_ms() -> int:
    return int(time.time() * 1000)


class RustOrchestratorBridge:
    """Thread-safe RPC client for ``transfer-core`` orchestrator methods."""

    def __init__(self, *, timeout: float = 2.0) -> None:
        self._timeout = max(0.25, float(timeout))

    def available(self) -> bool:
        try:
            return bool(rust_session().available())
        except Exception:
            return False

    def _call(self, method: str, params: dict[str, Any]) -> dict[str, Any] | None:
        if not self.available():
            return None
        try:
            result, _gen = rust_session().request(method, params, timeout=self._timeout)
            return result if isinstance(result, dict) else None
        except CoreUnavailable:
            return None
        except Exception as exc:
            logger.debug("Rust orchestrator RPC %s unavailable: %s", method, exc)
            return None

    def configure(self, *, global_data_cap: int, global_resolve_cap: int = 3) -> dict[str, Any] | None:
        return self._call(
            "orchestrator_configure",
            {"global_data_cap": max(1, int(global_data_cap)), "global_resolve_cap": max(1, int(global_resolve_cap))},
        )

    def sync_task(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        return self._call("orchestrator_sync_task", payload)

    def remove_task(self, task_id: str) -> dict[str, Any] | None:
        return self._call("orchestrator_remove_task", {"task_id": task_id})

    def reconcile(self, now_ms: int | None = None) -> dict[str, Any] | None:
        return self._call("orchestrator_reconcile", {"now_ms": _now_ms() if now_ms is None else int(now_ms)})

    def acquire_ctrl(self, host: str, route_id: str = "direct", now_ms: int | None = None) -> dict[str, Any] | None:
        return self._call(
            "orchestrator_acquire_ctrl",
            {"host": host, "route_id": route_id or "direct", "now_ms": _now_ms() if now_ms is None else int(now_ms)},
        )

    def report_outcome(self, report: dict[str, Any]) -> dict[str, Any] | None:
        payload = {"now_ms": _now_ms(), **report}
        return self._call("orchestrator_report_outcome", payload)

    def reset_host(self, host: str = "") -> dict[str, Any] | None:
        return self._call("orchestrator_reset_host", {"host": host})

    def snapshot(self) -> dict[str, Any] | None:
        return self._call("orchestrator_snapshot", {})


def rust_explore_rank(
    *,
    page_title: str,
    source_url: str,
    elements: list[dict[str, Any]],
    host_quality: dict[str, float] | None = None,
    timeout: float = 3.0,
) -> dict[str, Any] | None:
    """Invoke compiled Rust ``explore_rank`` over ``transfer-core`` IPC."""
    try:
        sess = rust_session()
        if not sess.available():
            return None
        result, _gen = sess.request(
            "explore_rank",
            {
                "page_title": page_title or "",
                "source_url": source_url or "",
                "elements": elements,
                "host_quality": dict(host_quality or {}),
            },
            timeout=timeout,
        )
        return result if isinstance(result, dict) else None
    except Exception as exc:
        logger.debug("Rust explore_rank fallback to Python: %s", exc)
        return None


rust_orchestrator = RustOrchestratorBridge()

"""Bounded-concurrency parallel installer for MossDL's stealth browser stack.

Coordinates downloading and verifying:
  1. Node.js driver (reuses system Node >= 20 or fetches only the single pinned binary)
  2. Slim Clearcote Chromium (HTTP Range partial-ZIP, skipping non-en locales & debug DLLs)
  3. Slim Camoufox Gecko (HTTP Range partial-ZIP, skipping 2 GB cross-OS fonts & addons)

Uses a bounded worker pool (``max_workers=2``) so network & disk throughput stay
fast without straining the user's machine or starving foreground UI responsiveness.
Each item tracks its own progress and errors independently.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Iterable, Optional

from . import camoufox_manager, clearcote_manager, node_driver_manager
from .telemetry import telemetry_bus

ALL_TARGETS: tuple[str, ...] = ("node", "clearcote", "camoufox")


def _idle_item(installed: bool = False, status: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    return {
        "running": False,
        "installed": installed,
        "percent": 100 if installed else 0,
        "message": "Installed" if installed else "",
        "error": None,
        "status": status,
    }


class StealthInstallCoordinator:
    """Thread-safe parallel coordinator for Node + Clearcote + Camoufox installation."""

    def __init__(
        self,
        *,
        max_workers: int = 2,
        node_status_fn: Callable[[], dict[str, Any]] = node_driver_manager.get_node_driver_status,
        node_install_fn: Callable[[Callable[[int, str], None]], dict[str, Any]] = lambda cb: node_driver_manager.ensure_node_driver(progress_callback=cb),
        clearcote_status_fn: Callable[[], dict[str, Any]] = clearcote_manager.get_clearcote_status,
        clearcote_install_fn: Callable[[Callable[[int, str], None]], dict[str, Any]] = lambda cb: clearcote_manager.install_clearcote(progress_callback=cb),
        camoufox_status_fn: Callable[[], dict[str, Any]] = camoufox_manager.get_camoufox_status,
        camoufox_install_fn: Callable[[Callable[[int, str], None]], dict[str, Any]] = lambda cb: camoufox_manager.install_camoufox(progress_callback=cb),
    ) -> None:
        self._max_workers = max(1, min(2, int(max_workers)))
        self._lock = threading.Lock()
        self._running = False
        self._items: dict[str, dict[str, Any]] = {k: _idle_item() for k in ALL_TARGETS}
        self._status_fns = {
            "node": node_status_fn,
            "clearcote": clearcote_status_fn,
            "camoufox": camoufox_status_fn,
        }
        self._install_fns = {
            "node": node_install_fn,
            "clearcote": clearcote_install_fn,
            "camoufox": camoufox_install_fn,
        }

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            items = {k: dict(v) for k, v in self._items.items()}
            active_items = [items[k] for k in ALL_TARGETS]
            overall = int(round(sum(int(it["percent"]) for it in active_items) / len(active_items)))
            return {
                "running": self._running,
                "overall_percent": overall,
                "items": items,
            }

    def start(self, targets: Optional[Iterable[str]] = None) -> dict[str, Any]:
        requested = tuple(t for t in (targets or ALL_TARGETS) if t in ALL_TARGETS)
        if not requested:
            requested = ALL_TARGETS

        with self._lock:
            if self._running:
                return self._snapshot_unlocked()
            self._running = True
            for key in ALL_TARGETS:
                st = self._safe_status(key)
                installed = bool(st.get("installed"))
                if key in requested and not installed:
                    self._items[key] = {
                        "running": True,
                        "installed": False,
                        "percent": 1,
                        "message": "Queued...",
                        "error": None,
                        "status": st,
                    }
                else:
                    self._items[key] = _idle_item(installed=installed, status=st)

        thread = threading.Thread(
            target=self._run_batch,
            args=(requested,),
            daemon=True,
            name="mossdl-stealth-installer",
        )
        thread.start()
        return self.snapshot()

    def _snapshot_unlocked(self) -> dict[str, Any]:
        items = {k: dict(v) for k, v in self._items.items()}
        overall = int(round(sum(int(items[k]["percent"]) for k in ALL_TARGETS) / len(ALL_TARGETS)))
        return {"running": self._running, "overall_percent": overall, "items": items}

    def _safe_status(self, key: str) -> dict[str, Any]:
        try:
            return dict(self._status_fns[key]())
        except Exception:
            return {"installed": False, "executable": None, "version": None, "size_mb": 0.0, "can_run": False}

    def _update(self, key: str, **patch: Any) -> None:
        with self._lock:
            self._items[key].update(patch)

    def _run_one(self, key: str) -> None:
        def _progress(pct: int, msg: str) -> None:
            self._update(key, running=True, percent=max(0, min(100, int(pct))), message=str(msg))

        try:
            status = self._install_fns[key](_progress)
            self._update(
                key,
                running=False,
                installed=bool(status.get("installed", True)),
                percent=100,
                message="Installed and verified",
                error=None,
                status=status,
            )
        except Exception as exc:
            telemetry_bus.record(
                level="WARN",
                subsystem="engine:stealth_installer",
                message=f"[STEALTH_INSTALL] {key} failed: {exc}",
                context={"target": key, "error": str(exc)},
                tier="engine",
            )
            self._update(
                key,
                running=False,
                installed=False,
                error=str(exc),
                message=f"Failed: {exc}",
            )

    def _run_batch(self, requested: tuple[str, ...]) -> None:
        try:
            with self._lock:
                pending = [k for k in ("node", "clearcote", "camoufox") if k in requested and self._items[k]["running"]]
            if not pending:
                return
            # Submit node + clearcote first; with max_workers=2, camoufox starts the instant node finishes.
            with ThreadPoolExecutor(max_workers=self._max_workers, thread_name_prefix="stealth-dl") as pool:
                futures = [pool.submit(self._run_one, key) for key in pending]
                for fut in futures:
                    fut.result()
        finally:
            with self._lock:
                self._running = False


stealth_install_job = StealthInstallCoordinator()

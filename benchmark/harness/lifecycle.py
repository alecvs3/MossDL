"""Harness-managed app lifecycle: start a resident client through ``isolation.launch``
(so it lives on the hidden desktop, in the benchmark job) and close it at the end.

Adapters opt in by mixing in ``ManagedApp`` *before* their Adapter base and setting
``app_candidates`` (default install paths) and optionally ``app_args``. The runner calls
``ensure_running()`` (with ``--manage-apps``) before ``check()``, and ``shutdown()`` after
the last scenario. An app that is already running is used as-is and never closed by
the harness: it was started outside the isolation layer, so the record says so.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import psutil

from . import isolation
from .adapters.base import Unavailable


def expand(path: str) -> Path:
    return Path(os.path.expandvars(path))


class ManagedApp:
    app_candidates: list[str] = []     # e.g. r"%LOCALAPPDATA%\Programs\Motrix\Motrix.exe"
    app_args: list[str] = []           # e.g. ["--background"]: start to tray, no main window
    app_ready_timeout_s = 120.0

    # -- discovery -------------------------------------------------------------------
    def app_argv(self) -> list[str] | None:
        configured = self.options.get("exe")  # type: ignore[attr-defined]
        candidates = [Path(configured)] if configured else [expand(c) for c in self.app_candidates]
        exe = next((path for path in candidates if path.is_file()), None)
        return None if exe is None else [str(exe), *self.app_args]

    def app_processes(self) -> list[psutil.Process]:
        names = {name.lower() for name in self.process_names}  # type: ignore[attr-defined]
        return [proc for proc in psutil.process_iter(["name"]) if (proc.info.get("name") or "").lower() in names]

    def app_ready(self) -> str | None:
        """None once the app answers its automation API, else why not (shown on timeout)."""
        try:
            self.check()  # type: ignore[attr-defined]
            return None
        except Unavailable as exc:
            return str(exc)

    # -- lifecycle -------------------------------------------------------------------
    def ensure_running(self) -> dict:
        """Start the app if it is not running; return how it is hosted, for the record."""
        running = self.app_processes()
        if running or self.app_ready() is None:
            outside = sorted(p.pid for p in running if p.pid not in set(isolation.owned_pids()))
            return {"managed": False, "note": f"already running outside the harness (pids {outside or '?'}): "
                    "its windows, priority and affinity are whatever the operator started it with"}
        argv = self.app_argv()
        if argv is None:
            raise Unavailable(f"{self.display_name}: executable not found in {self.app_candidates}; "  # type: ignore[attr-defined]
                              f"pass --opt {self.name}.exe=<path>")  # type: ignore[attr-defined]
        # CREATE_NO_WINDOW: console apps (aria2c) get no console; GUI apps ignore the flag.
        proc = isolation.launch(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self._app_proc = proc
        deadline = time.time() + self.app_ready_timeout_s
        reason = self.app_ready()
        while reason is not None:
            if time.time() > deadline:
                titles = [w["title"] for w in isolation.windows() if w["pid"] in set(isolation.owned_pids())]
                raise Unavailable(f"{self.display_name} not ready {self.app_ready_timeout_s:.0f}s after launch "  # type: ignore[attr-defined]
                                  f"({reason}); its windows on the benchmark desktop: {titles}")
            if proc.poll() is not None and not self.app_processes():
                raise Unavailable(f"{self.display_name} exited {proc.returncode} right after launch")  # type: ignore[attr-defined]
            time.sleep(0.5)  # polling the app's API for readiness, bounded by the deadline
            reason = self.app_ready()
        self.on_app_started()
        escaped = [p.pid for p in self.app_processes() if p.pid not in set(isolation.owned_pids())]
        info = {"managed": True, "argv": argv, "pid": proc.pid}
        if escaped and isolation.settings()["mode"] != "passthrough":
            # e.g. a Store/MSIX app or a single-instance hand-off: it runs outside the job
            # and the hidden desktop, so its windows can reach the operator's screen.
            info["note"] = f"processes outside the benchmark job: {escaped}"
            print(f"[{self.name}] WARNING: {info['note']}", flush=True)  # type: ignore[attr-defined]
        print(f"[{self.name}] started by the harness: {argv} (pid {proc.pid})", flush=True)  # type: ignore[attr-defined]
        return info

    def on_app_started(self) -> None:
        """Hook: re-read settings the app only writes once it is up (ports, tokens)."""

    def shutdown(self) -> None:
        """Close an app the harness started; leave an operator-started one alone."""
        proc = getattr(self, "_app_proc", None)
        if proc is None:
            return
        victims = list(self.app_processes())
        try:
            root = psutil.Process(proc.pid)
            victims += [root, *root.children(recursive=True)]
        except psutil.NoSuchProcess:
            print(f"[{self.name}] launcher pid {proc.pid} already exited; closing by image name", flush=True)  # type: ignore[attr-defined]
        for victim in victims:
            try:
                victim.kill()
            except psutil.NoSuchProcess:
                continue
        gone, alive = psutil.wait_procs(victims, timeout=15)
        print(f"[{self.name}] closed by the harness ({len(gone)} processes"  # type: ignore[attr-defined]
              + (f", still alive: {[p.pid for p in alive]}" if alive else "") + ")", flush=True)
        self._app_proc = None

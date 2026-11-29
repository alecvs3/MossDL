"""Single launch point for client processes, so isolation is applied in one place.

Every adapter that starts a client executable (the app itself, or a CLI that hands a
URL to a running instance) must go through ``launch``/``run`` here instead of calling
``subprocess`` directly. Adapters never need to know which mode is active.

Settings (``configure``, from the runner; METHODOLOGY section 5):
  desktop           name of a hidden desktop in WinSta0 (e.g. "MossDLBench"). Client
                    processes and all their descendants are created on it, so their
                    windows, dialogs and focus changes never reach the operator's
                    screen. It is never switched to.
  priority          priority class for every launched process tree (job-object limit,
                    so descendants get it too and clients cannot change it).
  cpus              logical CPUs the launched trees may use (job-object affinity).
  harness_priority, harness_cpus
                    the same for the harness process itself (runner, sampler and the
                    in-process harness server).

With none of these set the mode is ``passthrough``: plain ``subprocess``. Otherwise
every launched process joins one job object with KILL_ON_JOB_CLOSE, so nothing the
harness started survives it (``close`` ends them deliberately).

    python -m harness.isolation windows [--desktop NAME]   # list visible windows on a desktop
    python -m harness.isolation demo [--cpus 8-15] -- <exe> [args]   # launch hidden, report, close

Limits: a Store/MSIX app (e.g. Windows 11 Notepad: notepad.exe is a stub that asks the
AppX service to start the packaged app) is started by the system, outside the job and
on the operator's desktop. Every benchmarked client is a classic Win32 install.
Toast notifications go through the notification platform, not a desktop, so turn
completion notifications off in every client (METHODOLOGY section 5, rule 4).
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import threading
import time
from typing import Any

import psutil

_settings: dict[str, Any] = {"mode": "passthrough", "desktop": None, "priority": None, "cpus": None,
                             "harness_priority": None, "harness_cpus": None}
_state: dict[str, Any] = {"job": None, "desktop_handle": None, "proxy": None}
_local = threading.local()
_lock = threading.Lock()


def parse_cpus(text: str | None) -> list[int] | None:
    """'4-15' or '0,2,4-7' -> sorted logical CPU indices; None/'' -> None."""
    if not text:
        return None
    cpus: set[int] = set()
    for part in str(text).split(","):
        low, _, high = part.strip().partition("-")
        cpus.update(range(int(low), int(high or low) + 1))
    count = psutil.cpu_count() or 1
    if not cpus or max(cpus) >= count:
        raise ValueError(f"cpu set {text!r} outside 0-{count - 1}")
    return sorted(cpus)


def configure(**settings: Any) -> None:
    """Set isolation options once, from the runner, before any client is launched."""
    for key in ("cpus", "harness_cpus"):
        if isinstance(settings.get(key), str):
            settings[key] = parse_cpus(settings[key])
    for key in ("priority", "harness_priority"):
        if settings.get(key):
            from .win32 import PRIORITY_CLASSES  # validated here, not at first launch
            if settings[key] not in PRIORITY_CLASSES:
                raise ValueError(f"{key} must be one of {sorted(PRIORITY_CLASSES)}")
    _settings.update(settings)
    isolated = any(_settings.get(key) for key in ("desktop", "priority", "cpus"))
    _settings["mode"] = "isolated" if isolated else "passthrough"
    if isolated and sys.platform != "win32":
        raise RuntimeError("isolation modes are Windows-only; use passthrough or a separate machine")
    _apply_to_harness()


def _apply_to_harness() -> None:
    me = psutil.Process()
    if _settings.get("harness_priority"):
        from .win32 import PRIORITY_CLASSES
        me.nice(PRIORITY_CLASSES[_settings["harness_priority"]])
    if _settings.get("harness_cpus"):
        me.cpu_affinity(_settings["harness_cpus"])


def settings() -> dict[str, Any]:
    """The active isolation settings, recorded in the environment and every result."""
    return dict(_settings)


# ---- process creation ---------------------------------------------------------------
class _WinapiProxy:
    """Stands in for ``subprocess._winapi``: diverts CreateProcess to win32.create_process
    only for the thread currently inside an isolated launch; everything else is the real
    module, so unrelated subprocess calls are untouched."""

    def __init__(self, real) -> None:
        self._real = real

    def __getattr__(self, name):
        return getattr(self._real, name)

    def CreateProcess(self, executable, args, _pa, _ta, inherit, flags, env, cwd, startupinfo):  # noqa: N802
        target = getattr(_local, "target", None)
        if target is None:
            return self._real.CreateProcess(executable, args, _pa, _ta, inherit, flags, env, cwd, startupinfo)
        from . import win32
        return win32.create_process(executable, args, inherit, flags, env, cwd, startupinfo, **target)


class _IsolatedPopen(subprocess.Popen):
    def _execute_child(self, *args, **kwargs):  # type: ignore[override]
        _local.target = _target()
        try:
            super()._execute_child(*args, **kwargs)
        finally:
            _local.target = None


def _target() -> dict:
    from . import win32
    with _lock:
        if _state["proxy"] is None:
            _state["proxy"] = subprocess._winapi = _WinapiProxy(subprocess._winapi)  # type: ignore[attr-defined]
        if _state["job"] is None:
            _state["job"] = win32.create_job(_settings.get("priority"), _settings.get("cpus"))
        desktop = _settings.get("desktop")
        if desktop and _state["desktop_handle"] is None:
            _state["desktop_handle"] = win32.create_desktop(desktop)
    return {"desktop": f"WinSta0\\{desktop}" if desktop else None, "job": _state["job"]}


def launch(argv: list[str], **popen_kwargs: Any) -> subprocess.Popen:
    """Start a long-lived client process (GUI app, headless worker)."""
    if _settings["mode"] == "passthrough":
        return subprocess.Popen(argv, **popen_kwargs)
    return _IsolatedPopen(argv, **popen_kwargs)


def run(argv: list[str], *, timeout: float = 60, check: bool = True, **kwargs: Any) -> subprocess.CompletedProcess:
    """Run a short-lived client command (e.g. ``IDMan.exe /d URL``) to completion."""
    if _settings["mode"] == "passthrough":
        return subprocess.run(argv, timeout=timeout, check=check, **kwargs)
    data = kwargs.pop("input", None)
    if kwargs.pop("capture_output", False):
        kwargs.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if data is not None:
        kwargs["stdin"] = subprocess.PIPE
    with launch(argv, **kwargs) as proc:
        try:
            out, err = proc.communicate(data, timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
    if check and proc.returncode:
        raise subprocess.CalledProcessError(proc.returncode, argv, out, err)
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


# ---- observation / teardown --------------------------------------------------------
def owned_pids() -> list[int]:
    """Every live process the harness launched, and their descendants (the job's members)."""
    if _state["job"] is None:
        return []
    from . import win32
    return win32.job_pids(_state["job"])


def windows(desktop: str | None = None) -> list[dict]:
    """Visible top-level windows on the benchmark desktop (or another one by name)."""
    name = desktop or _settings.get("desktop")
    if not name:
        return []
    from . import win32
    return [{k: v for k, v in item.items() if k != "hwnd"} for item in win32.desktop_windows(name)]


def close() -> list[int]:
    """End every process the harness launched (job close) and release the desktop."""
    from . import win32
    ended = owned_pids()
    if _state["job"] is not None:
        win32.close_handle(_state["job"])  # KILL_ON_JOB_CLOSE terminates the members
        _state["job"] = None
        psutil.wait_procs([p for p in (_proc(pid) for pid in ended) if p], timeout=10)
    if _state["desktop_handle"] is not None:
        win32.close_desktop(_state["desktop_handle"])
        _state["desktop_handle"] = None
    return ended


def _proc(pid: int) -> psutil.Process | None:
    try:
        return psutil.Process(pid)
    except psutil.NoSuchProcess:
        return None  # already gone: nothing to wait for


def _demo(argv: list[str], desktop: str, wait_s: float, cpus: str | None) -> int:
    configure(desktop=desktop, priority="above_normal", cpus=cpus)
    proc = launch(argv)
    deadline = time.time() + wait_s
    hidden: list[dict] = []
    while time.time() < deadline and not any(w["title"] for w in hidden):  # wait for a titled window
        hidden = [w for w in windows() if w["pid"] in set(owned_pids())]
        time.sleep(0.2)  # polling for the app's first window, bounded by --wait
    tree = set(owned_pids())
    # ConPTY's conhost keeps a zero-size, never-painted "PseudoConsoleWindow" on the session's
    # default desktop (GetConsoleWindow compatibility); listed separately, it cannot be seen.
    on_default = [w for w in windows("Default") if w["pid"] in tree]
    leaked = [w for w in on_default if w["class"] != "PseudoConsoleWindow"]
    me = psutil.Process(proc.pid)
    print(f"pid {proc.pid}; job members {sorted(tree)}; priority {me.nice():#x}; affinity {me.cpu_affinity()}")
    if len(on_default) != len(leaked):
        print(f"ConPTY helper windows on the operator's desktop (zero-size, invisible): {len(on_default) - len(leaked)}")
    print(f"windows on {desktop}: {hidden}")
    print(f"windows of the tree on the operator's desktop (must be empty): {leaked}")
    print(f"closed: {close()}; exit code {proc.wait(timeout=10)}")
    return 0 if hidden and not leaked else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("windows", "demo"))
    parser.add_argument("command", nargs="*")
    parser.add_argument("--desktop", default="MossDLBench")
    parser.add_argument("--wait", type=float, default=15.0)
    parser.add_argument("--cpus", default=None, help="demo: also pin the tree, e.g. 8-15")
    args = parser.parse_args(argv)
    if args.action == "windows":
        try:
            found = windows(args.desktop)
        except FileNotFoundError:
            print(f"desktop {args.desktop!r} does not exist: no harness run is holding it open")
            return 0
        for item in found:
            print(item)
        return 0
    return _demo(args.command or [r"C:\Windows\System32\charmap.exe"], args.desktop, args.wait, args.cpus)


if __name__ == "__main__":
    raise SystemExit(main())

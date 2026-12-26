"""Windows-safe process execution, process-tree cleanup, and live heartbeats.

Shared by scripts/check_all.py and scripts/run_all_tests.py so neither runner
can hang on Windows pipe-handle inheritance or leave orphaned sidecars behind.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping


@dataclass(frozen=True)
class ProcResult:
    returncode: int | None
    seconds: float
    timed_out: bool
    output: str
    log_path: Path
    error: str | None = None


def _create_win32_kill_on_close_job():
    """Return a Win32 Job Object handle configured to kill all children on close."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE (0x2000) | JOB_OBJECT_LIMIT_BREAKAWAY_OK (0x800)
        info.BasicLimitInformation.LimitFlags = 0x2000
        # JobObjectExtendedLimitInformation = 9
        ok = kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
        if not ok:
            kernel32.CloseHandle(job)
            return None
        return job
    except Exception:
        return None


def _assign_process_to_job(job, proc: subprocess.Popen) -> bool:
    if not job or os.name != "nt":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.kernel32.AssignProcessToJobObject(job, int(proc._handle)))
    except Exception:
        return False


def _close_win32_job(job) -> None:
    if not job or os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.kernel32.CloseHandle(job)
    except Exception:
        pass


def _kill_process_tree(proc: subprocess.Popen, job=None) -> None:
    """Force-terminate a process and every descendant cleanly."""
    if os.name == "nt":
        if job:
            _close_win32_job(job)
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    try:
        proc.wait(timeout=5)
    except Exception:
        pass


def run_managed(
    command: list[str],
    *,
    cwd: Path | str,
    env: Mapping[str, str],
    timeout: int,
    log_path: Path,
) -> ProcResult:
    """Run command with file-backed output and guaranteed process-tree cleanup."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    popen_kwargs: dict = {
        "cwd": str(cwd),
        "env": dict(env),
        "stdin": subprocess.DEVNULL,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    else:
        popen_kwargs["start_new_session"] = True

    job = _create_win32_kill_on_close_job()
    timed_out = False
    returncode: int | None = None
    try:
        with log_path.open("w", encoding="utf-8", errors="replace") as log_file:
            popen_kwargs["stdout"] = log_file
            popen_kwargs["stderr"] = subprocess.STDOUT
            proc = subprocess.Popen(command, **popen_kwargs)
            assigned = _assign_process_to_job(job, proc)
            try:
                returncode = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                _kill_process_tree(proc, job if assigned else None)
                job = None
            finally:
                if job is not None:
                    _close_win32_job(job)
                    job = None
    except OSError as exc:
        if job is not None:
            _close_win32_job(job)
        return ProcResult(
            returncode=None,
            seconds=round(time.monotonic() - started, 2),
            timed_out=False,
            output="",
            log_path=log_path,
            error=type(exc).__name__,
        )

    try:
        output = log_path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        output = ""
    return ProcResult(
        returncode=returncode,
        seconds=round(time.monotonic() - started, 2),
        timed_out=timed_out,
        output=output,
        log_path=log_path,
    )


def python_watchdog_command(unittest_args: list[str], timeout: int) -> list[str]:
    """Wrap `unittest` with C-level faulthandler stack dump + exit before timeout."""
    dump_after = max(5, timeout - 2)
    bootstrap = (
        "import faulthandler, socket, sys, unittest; "
        # http.server looks up its own name on every start, which takes seconds on a Mac without reverse DNS.
        "lookup = socket.getfqdn; "
        "socket.getfqdn = lambda name='': name if name in ('127.0.0.1', '::1', 'localhost') else lookup(name); "
        "faulthandler.enable(); "
        f"faulthandler.dump_traceback_later({dump_after}, exit=True); "
        "unittest.main(module=None, argv=['unittest', *sys.argv[1:]])"
    )
    return [sys.executable, "-c", bootstrap, *unittest_args]


class Heartbeat:
    """Periodic status reporter for active concurrent jobs."""

    def __init__(self, interval: float = 20.0, label: str = "running") -> None:
        self._interval = interval
        self._label = label
        self._lock = threading.Lock()
        self._active: dict[str, float] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start_job(self, name: str) -> None:
        with self._lock:
            self._active[name] = time.monotonic()

    def finish_job(self, name: str) -> None:
        with self._lock:
            self._active.pop(name, None)

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            now = time.monotonic()
            with self._lock:
                items = sorted(self._active.items(), key=lambda pair: pair[1])
            if not items:
                continue
            shown = ", ".join(f"{name} ({int(now - started)}s)" for name, started in items[:5])
            extra = f" +{len(items) - 5} more" if len(items) > 5 else ""
            print(f"... {self._label} ({len(items)}): {shown}{extra}", flush=True)

    def __enter__(self) -> Heartbeat:
        if self._interval > 0:
            self._thread = threading.Thread(target=self._loop, daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)

"""Find, launch and stop runner processes. Runs are detached and found again by scanning."""

from __future__ import annotations

import ctypes
import json
import logging
import subprocess
import sys
import threading
import time

import psutil

from . import config, paths
from .paths import BadRequest

log = logging.getLogger("dashboard.procs")
SCAN_TTL_S = 3.0
GRACE_S = 25.0

_lock = threading.Lock()         # scan cache
_start_lock = threading.Lock()   # one Start at a time
_cache: tuple[float, list[dict]] = (-SCAN_TTL_S, [])
_stopping: dict[str, str] = {}   # run id -> what Stop is doing
_seen: dict[tuple[int, float], list[str] | None] = {}  # argv of runner processes; it never changes


def _cmdline(proc: psutil.Process) -> list[str] | None:
    """argv if this is a runner process, else None."""
    try:
        key = (proc.pid, proc.create_time())
        if key not in _seen:
            line = proc.cmdline()
            _seen[key] = line if "harness.runner" in line[1:4] else None
        return _seen[key]
    except (psutil.NoSuchProcess, psutil.AccessDenied) as exc:
        log.debug("skip pid %s: %s", proc.pid, exc)  # exited mid-scan, or another user's python
        return None


def _scan() -> list[dict]:
    found: dict[int, dict] = {}
    for proc in psutil.process_iter(["name"]):
        line = _cmdline(proc) if (proc.info["name"] or "").lower().startswith("python") else None
        if line is None:
            continue  # not a python process running harness.runner
        try:
            found[proc.pid] = {"pid": proc.pid, "ppid": proc.ppid(), "started": proc.create_time(), "argv": line}
        except psutil.NoSuchProcess as exc:
            log.debug("runner exited during scan: %s", exc)
    runners = []
    for info in found.values():
        if any(other["ppid"] == info["pid"] for other in found.values()):
            continue  # the Store python.exe alias; the real interpreter is its child and is listed instead
        root = info
        while root["ppid"] in found:
            root = found[root["ppid"]]
        runners.append({**info, "root_pid": root["pid"], "root_started": root["started"], "run_id": _run_id(info)})
    return sorted(runners, key=lambda r: r["started"])


def _run_id(info: dict) -> str | None:
    line = info["argv"]
    for index, part in enumerate(line):
        if part == "--run-id" and index + 1 < len(line):
            return line[index + 1]
        if part.startswith("--run-id="):
            return part.partition("=")[2]
    recent = [rid for rid in paths.run_ids() if paths.file(rid, "env.json").is_file()
              and paths.file(rid, "env.json").stat().st_mtime >= info["started"]]
    return recent[0] if recent else None  # default (time-stamped) id: the newest run since it started


def runners(fresh: bool = False) -> list[dict]:
    global _cache
    with _lock:
        if fresh or time.monotonic() - _cache[0] > SCAN_TTL_S:
            _cache = (time.monotonic(), _scan())
        return list(_cache[1])


def runner_for(rid: str, fresh: bool = False) -> dict | None:
    return next((r for r in runners(fresh) if r["run_id"] == rid), None)


def stopping(rid: str) -> str | None:
    return _stopping.get(rid)


def tree(pid: int) -> list[psutil.Process]:
    """The process and its live descendants; [] if it is gone."""
    try:
        root = psutil.Process(pid)
        return [root, *root.children(recursive=True)]
    except psutil.NoSuchProcess:
        return []


# ---- start ---------------------------------------------------------------------------
def start(run_config: dict, *, resume: bool = False, allow_concurrent: bool = False) -> dict:
    """Launch the runner detached (``resume``: continue this run-id)."""
    rid = run_config["run_id"]
    with _start_lock:
        active = runners(fresh=True)
        if any(r["run_id"] == rid for r in active):
            raise BadRequest(f"{rid} is already running")
        if active and not allow_concurrent:
            raise BadRequest(f"a benchmark is already running ({active[0]['run_id']}); only one may run at a time")
        if not resume and any(paths.file(rid, kind).exists() for kind in ("jsonl", "events.jsonl", "log")):
            raise BadRequest(f"results for {rid} already exist; choose another run-id or use Resume")
        command = config.argv(run_config, resume)
        paths.RESULTS.mkdir(parents=True, exist_ok=True)
        with paths.file(rid, "log").open("ab") as handle:
            stamp = time.strftime("%Y-%m-%d %H:%M:%S")
            handle.write(f"[dashboard] {stamp} {subprocess.list2cmdline(command)}\n".encode())
            handle.flush()
            proc = _spawn(command, handle)
        try:
            born = psutil.Process(proc.pid).create_time()
        except psutil.NoSuchProcess:
            born = None  # already exited; its log says why
        paths.file(rid, "dashboard.json").write_text(json.dumps(
            {"config": run_config, "pid": proc.pid, "create_time": born, "argv": command}, indent=2),
            encoding="utf-8")
        runners(fresh=True)
    log.info("started %s as pid %s", rid, proc.pid)
    threading.Thread(target=_reap, args=(proc, rid), daemon=True).start()
    return {"run_id": rid, "pid": proc.pid}


def _spawn(command: list[str], output) -> subprocess.Popen:
    # A console of its own that is never shown: console clients inherit it instead of opening a
    # window, closing the dashboard's terminal does not reach it, and Stop can send it Ctrl+C.
    # Break away from any kill-on-close job the dashboard itself lives in.
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "NORMAL_PRIORITY_CLASS", 0)
    breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0)
    if sys.platform == "win32":
        ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)  # children must not inherit "ignore Ctrl+C"
    kwargs = {"cwd": paths.BENCHMARK, "stdin": subprocess.DEVNULL, "stdout": output, "stderr": subprocess.STDOUT}
    try:
        return subprocess.Popen(command, creationflags=flags | breakaway, **kwargs)
    except PermissionError as exc:
        log.warning("the parent job refuses breakaway (%s); the run may end with the dashboard's parent", exc)
        return subprocess.Popen(command, creationflags=flags, **kwargs)


def _reap(proc: subprocess.Popen, rid: str) -> None:
    log.info("%s exited with code %s", rid, proc.wait())
    runners(fresh=True)


# ---- stop ----------------------------------------------------------------------------
def stop(rid: str) -> dict:
    runner = runner_for(rid, fresh=True)
    if runner is None:
        raise BadRequest(f"{rid} is not running")
    if rid not in _stopping:
        _stopping[rid] = "asking the runner to finish cleanly"
        threading.Thread(target=_stop, args=(rid, runner), daemon=True).start()
    return {"run_id": rid, "stopping": _stopping.get(rid)}


def _stop(rid: str, runner: dict) -> None:
    try:
        members = tree(runner["root_pid"])
        saved = paths.read_json(paths.file(rid, "dashboard.json"))
        ours = (saved.get("pid"), saved.get("create_time")) == (runner["root_pid"], runner["root_started"])
        if ours and _interrupt(runner["pid"], members):
            psutil.wait_procs([p for p in members if p.pid == runner["pid"]], timeout=GRACE_S)
        else:
            log.info("%s: no private console to interrupt; ending its processes directly", rid)
        psutil.wait_procs(members, timeout=3)  # the job closing takes the clients with it
        left = [p for p in members if p.is_running()]  # is_running also rejects a reused pid
        if left:
            _stopping[rid] = f"ending {len(left)} process(es)"
            _kill(left)
        with paths.file(rid, "log").open("a", encoding="utf-8") as handle:
            how = f"ended {len(left)} process(es)" if left else "clean exit"
            handle.write(f"[dashboard] stopped by the operator ({how})\n")
    except (OSError, BadRequest, psutil.Error) as exc:
        log.exception("stopping %s failed: %s", rid, exc)
    finally:
        _stopping.pop(rid, None)
        runners(fresh=True)


def _interrupt(pid: int, members: list[psutil.Process]) -> bool:
    """Ctrl+C in the runner's private console, so it runs its own clean-up (restores client settings)."""
    helper = [sys.executable, "-m", "harness.dashboard.console_stop", str(pid), *(str(p.pid) for p in members)]
    try:
        done = subprocess.run(helper, cwd=paths.BENCHMARK, timeout=10, capture_output=True, text=True,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("clean stop of pid %s not possible: %s", pid, exc)
        return False
    log.info("console_stop %s: exit %s %s", pid, done.returncode, done.stdout.strip() or done.stderr.strip())
    return done.returncode == 0


def _kill(members: list[psutil.Process]) -> None:
    for proc in members:  # the runner first: its death also closes its kill-on-close job
        try:
            proc.kill()
        except psutil.NoSuchProcess as exc:
            log.debug("already gone: %s", exc)
    _, alive = psutil.wait_procs(members, timeout=10)
    if alive:
        log.error("still alive after kill: %s", [p.pid for p in alive])

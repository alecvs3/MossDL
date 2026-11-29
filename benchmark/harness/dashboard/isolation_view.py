"""Isolation panel data: mode, hidden desktop and its windows, managed processes, outside CPU."""

from __future__ import annotations

import logging
import threading
import time

import psutil

from .. import isolation
from . import paths, procs, progress

log = logging.getLogger("dashboard.isolation")
DEFAULT_DESKTOP = "MossDLBench"
_PRIORITIES = {0x40: "idle", 0x4000: "below_normal", 0x20: "normal", 0x8000: "above_normal", 0x80: "high",
               0x100: "realtime"}


class Monitor:
    """CPU shares between two calls; only samples while somebody has the panel open."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.mark: tuple[float, float, dict] | None = None
        self.shares: dict = {"outside_pct": None, "benchmark_pct": None, "total_pct": None, "window_s": None}
        self.per_pid: dict[int, float] = {}

    def sample(self, cpu_by_pid: dict[tuple, float]) -> None:
        with self.lock:
            now, times = time.monotonic(), psutil.cpu_times()
            busy = times.user + times.system
            if self.mark is None or now - self.mark[0] > 30:  # first look, or the panel was closed for a while
                self.mark = (now, busy, cpu_by_pid)
                return
            span = now - self.mark[0]
            if span < 1.0:
                return  # several viewers: keep the last window rather than a noisy short one
            before = self.mark[2]
            used = {key: max(0.0, cpu - before.get(key, 0.0)) for key, cpu in cpu_by_pid.items()}
            cpus = psutil.cpu_count() or 1
            scale = 100.0 / (span * cpus)
            total, bench = (busy - self.mark[1]) * scale, sum(used.values()) * scale
            self.shares = {"total_pct": total, "benchmark_pct": bench, "outside_pct": max(0.0, total - bench),
                           "window_s": span}
            self.per_pid = {key[0]: value * scale for key, value in used.items()}
            self.mark = (now, busy, cpu_by_pid)


_monitor = Monitor()


def _windows(desktop: str) -> tuple[list[dict] | None, str | None]:
    try:
        return isolation.windows(desktop), None
    except FileNotFoundError:
        return None, "the hidden desktop does not exist: no run is holding it open"
    except OSError as exc:
        log.warning("cannot list windows on %s: %s", desktop, exc)
        return None, str(exc)


def _process(proc: psutil.Process, role: str) -> dict | None:
    try:
        with proc.oneshot():
            times = proc.cpu_times()
            return {"pid": proc.pid, "name": proc.name(), "role": role, "cpu_s": times.user + times.system,
                    "born": proc.create_time(), "rss_mib": proc.memory_info().rss / 2**20,
                    "priority": _PRIORITIES.get(proc.nice(), str(proc.nice())), "affinity": proc.cpu_affinity()}
    except (psutil.NoSuchProcess, psutil.AccessDenied) as exc:
        log.debug("pid %s not shown: %s", proc.pid, exc)  # ended between listing and reading it
        return None


def _members(runner: dict | None, windows: list[dict]) -> list[dict]:
    """Runner, its descendants, and owners of windows on the hidden desktop (a resident app whose
    launcher already exited is no longer a descendant, but its window gives it away)."""
    found: dict[int, dict] = {}
    if runner:
        for proc in procs.tree(runner["root_pid"]):
            item = _process(proc, "harness" if proc.pid in (runner["pid"], runner["root_pid"]) else "client")
            if item:
                found[item["pid"]] = item
    for pid in {w["pid"] for w in windows}:
        for proc in procs.tree(pid) if pid not in found else []:
            item = _process(proc, "client")
            if item:
                found.setdefault(item["pid"], item)
    return sorted(found.values(), key=lambda p: (p["role"] != "harness", p["name"].lower(), p["pid"]))


def panel() -> dict:
    runners = procs.runners()
    runner = runners[0] if runners else None
    rid = runner["run_id"] if runner else None
    env = paths.read_json(paths.file(rid, "env.json")) if rid else {}
    settings = env.get("isolation") or {}
    desktop = settings.get("desktop") or DEFAULT_DESKTOP
    windows, problem = _windows(desktop)
    members = _members(runner, windows or [])
    _monitor.sample({(p["pid"], p["born"]): p["cpu_s"] for p in members})
    for item in members:
        item["cpu_pct"] = _monitor.per_pid.get(item["pid"])
    recent = []
    if rid:
        track = progress.tracker(rid)
        track.refresh()
        recent = [{"client": t["client"], "scenario": t["scenario"], "pct": t["noise_pct"], "rejected": t["rejected"]}
                  for t in list(track.feed) if t["noise_pct"] is not None][-20:]
    return {"run_id": rid, "active_runs": [r["run_id"] for r in runners], "settings": settings, "desktop": desktop,
            "windows": windows, "windows_problem": problem, "processes": members, "cpu": _monitor.shares,
            "threshold_pct": (env.get("argv") or {}).get("max_outside_cpu"), "recent_noise": recent,
            "logical_cpus": psutil.cpu_count()}

"""Noise guard: how much of the machine was used by processes OUTSIDE the benchmark
while a trial ran (the operator's own activity, updates, indexers, another run).

    outside CPU = machine busy CPU-seconds - client tree CPU - harness process CPU

Machine busy time is user+system over all logical CPUs (psutil.cpu_times). Client
tree CPU comes from TreeSampler; the harness process (runner, sampler, in-process
server) is benchmark load too and is subtracted. ``peak`` is the worst window of at
least ``peak_window_s``. The top outside processes are found by diffing one process
snapshot at the start against one at the end (processes that live only inside the
window are in the total but not in the top list).

Disk: machine-wide read/write bytes (psutil.disk_io_counters) are recorded as is.
Windows per-process I/O counters include network and pipe I/O, so the per-process
outside figure is labelled "io" and is a load indicator, not disk bytes.
"""

from __future__ import annotations

import os
import time

import psutil


def _busy() -> float:
    times = psutil.cpu_times()
    return times.user + times.system


def _self_cpu() -> float:
    return sum(psutil.Process().cpu_times()[:2])


def _disk() -> tuple[int, int]:
    counters = psutil.disk_io_counters()
    return (counters.read_bytes, counters.write_bytes) if counters else (0, 0)


def _snapshot() -> dict[int, tuple[str, float, int, float]]:
    """pid -> (name, cpu seconds, io bytes, create time); unreadable fields count as 0."""
    snap = {}
    for proc in psutil.process_iter(["name", "cpu_times", "io_counters", "create_time"]):
        info = proc.info
        cpu = sum(info["cpu_times"][:2]) if info.get("cpu_times") else 0.0
        io = info.get("io_counters")
        snap[proc.pid] = (info.get("name") or "?", cpu, (io.read_bytes + io.write_bytes) if io else 0,
                          info.get("create_time") or 0.0)
    return snap


class NoiseMeter:
    def __init__(self, peak_window_s: float = 1.0) -> None:
        self.cpus = psutil.cpu_count() or 1
        self.peak_window_s = peak_window_s
        self.peak_pct = 0.0
        self._t0 = self._mark_t = time.perf_counter()
        self._busy0 = self._mark_busy = _busy()
        self._self0 = self._mark_self = _self_cpu()
        self._mark_tree = 0.0
        self._disk0 = _disk()
        self._snap0 = _snapshot()

    def sample(self, tree_cpu_s: float) -> None:
        """Call from the sampler thread with the tree's CPU-seconds since the window opened."""
        now = time.perf_counter()
        if now - self._mark_t < self.peak_window_s:
            return
        busy, mine = _busy(), _self_cpu()
        outside = (busy - self._mark_busy) - (tree_cpu_s - self._mark_tree) - (mine - self._mark_self)
        self.peak_pct = max(self.peak_pct, 100.0 * max(0.0, outside) / ((now - self._mark_t) * self.cpus))
        self._mark_t, self._mark_busy, self._mark_self, self._mark_tree = now, busy, mine, tree_cpu_s

    def stop(self, tree_cpu_s: float, tree_pids: set[int]) -> dict:
        elapsed = max(1e-6, time.perf_counter() - self._t0)
        outside = max(0.0, (_busy() - self._busy0) - tree_cpu_s - (_self_cpu() - self._self0))
        read, write = (b - a for a, b in zip(self._disk0, _disk()))
        excluded = tree_pids | {os.getpid()} | {p.pid for p in psutil.Process().children(recursive=True)}
        top, io_total = [], 0
        for pid, (name, cpu, io, born) in _snapshot().items():
            if pid in excluded or pid == 0:  # pid 0 is the idle process
                continue
            before = self._snap0.get(pid)
            if before and before[3] != born:
                before = None  # pid reused by a new process
            cpu_d, io_d = cpu - (before[1] if before else 0.0), io - (before[2] if before else 0)
            io_total += max(0, io_d)
            if cpu_d > 0.05:
                top.append((cpu_d, name, pid))
        top.sort(reverse=True)
        return {"duration_s": elapsed, "logical_cpus": self.cpus,
                "outside_cpu_seconds": outside,
                "outside_cpu_pct_machine": 100.0 * outside / (elapsed * self.cpus),
                "outside_cpu_peak_pct_machine": self.peak_pct,
                "peak_window_s": self.peak_window_s,
                "outside_top": [{"name": n, "pid": p, "cpu_s": round(c, 2)} for c, n, p in top[:5]],
                "outside_io_bytes": io_total,
                "system_disk_read_bytes": read, "system_disk_write_bytes": write}

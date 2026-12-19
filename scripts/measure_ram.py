#!/usr/bin/env python3
"""Measure MossDL process tree RAM, CPU%, and committed memory regions (Windows).

Separates app processes (shell, WebView2, transfer-core, Python engine, plugin
workers, archive-worker) from tauri dev toolchain processes (node/vite, esbuild,
cargo, cmd, conhost) so benchmarks reflect real application footprint.
"""

from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import json
import subprocess
import sys
import time
from collections import Counter
from typing import Any

DEV_TOOL_NAMES = {"cargo.exe", "esbuild.exe", "cmd.exe", "conhost.exe"}
DEV_TOOL_CMD_HINTS = ("tauri.js", "vite.js", "npm run", "npm.cmd", "npm-cli.js")
ROOT_NAMES = {"transfer-manager.exe", "mossdl.exe", "transfer-core.exe", "archive-worker.exe"}


class _MEMORY_BASIC_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_void_p),
        ("AllocationBase", ctypes.c_void_p),
        ("AllocationProtect", wintypes.DWORD),
        ("PartitionId", wintypes.WORD),
        ("RegionSize", ctypes.c_size_t),
        ("State", wintypes.DWORD),
        ("Protect", wintypes.DWORD),
        ("Type", wintypes.DWORD),
    ]


class _PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


def _classify(name: str, cmd: str) -> str:
    low_name = name.lower()
    low_cmd = cmd.lower()
    if low_name in DEV_TOOL_NAMES:
        return "dev_tool"
    if low_name == "node.exe" and any(h in low_cmd for h in DEV_TOOL_CMD_HINTS):
        return "dev_tool"
    if low_name == "msedgewebview2.exe":
        if "--type=renderer" in low_cmd:
            return "webview_renderer"
        if "--type=gpu-process" in low_cmd:
            return "webview_gpu"
        return "webview_other"
    if low_name == "python.exe":
        if "engine.plugin_worker" in low_cmd:
            return "plugin_worker"
        if "engine.service" in low_cmd:
            return "python_engine"
        return "python_other"
    if low_name == "transfer-core.exe":
        return "transfer_core"
    if low_name in ("transfer-manager.exe", "mossdl.exe"):
        return "shell"
    return "app_other"


def _query_processes() -> list[dict[str, Any]]:
    ps = (
        "Get-CimInstance Win32_Process | Select-Object "
        "ProcessId,ParentProcessId,Name,CommandLine,WorkingSetSize,PrivatePageCount,"
        "ThreadCount,HandleCount | ConvertTo-Json -Compress"
    )
    out = subprocess.check_output(
        ["powershell", "-NoProfile", "-Command", ps],
        text=True,
        stderr=subprocess.DEVNULL,
    )
    data = json.loads(out)
    return data if isinstance(data, list) else [data]


def _sample_cpu_ms(pids: list[int]) -> dict[int, float]:
    if not pids:
        return {}
    id_list = ",".join(str(p) for p in pids)
    ps = (
        f"Get-Process -Id {id_list} -ErrorAction SilentlyContinue | "
        "ForEach-Object { @{id=$_.Id; ms=$_.TotalProcessorTime.TotalMilliseconds; "
        "peak_priv=$_.PeakPagedMemorySize64; peak_ws=$_.PeakWorkingSet64} } | "
        "ConvertTo-Json -Compress"
    )
    out = subprocess.check_output(
        ["powershell", "-NoProfile", "-Command", ps],
        text=True,
        stderr=subprocess.DEVNULL,
    ).strip()
    if not out:
        return {}
    data = json.loads(out)
    items = data if isinstance(data, list) else [data]
    return {int(x["id"]): float(x["ms"]) for x in items}


def _memory_details(pid: int) -> tuple[float, float, float]:
    """Return (WS_MB, Private_MB, PeakPrivate_MB) via GetProcessMemoryInfo."""
    k32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi
    k32.OpenProcess.restype = wintypes.HANDLE
    h = k32.OpenProcess(0x0410, False, pid)
    if not h:
        return 0.0, 0.0, 0.0
    try:
        c = _PROCESS_MEMORY_COUNTERS_EX()
        c.cb = ctypes.sizeof(c)
        if not psapi.GetProcessMemoryInfo(h, ctypes.byref(c), c.cb):
            return 0.0, 0.0, 0.0
        mb = 1024 * 1024
        return c.WorkingSetSize / mb, c.PrivateUsage / mb, c.PeakPagefileUsage / mb
    finally:
        k32.CloseHandle(h)


def _private_regions_summary(pid: int) -> dict[str, Any]:
    """Read-only VirtualQueryEx region size summary (never reads memory contents)."""
    k32 = ctypes.windll.kernel32
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.VirtualQueryEx.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        ctypes.POINTER(_MEMORY_BASIC_INFORMATION),
        ctypes.c_size_t,
    ]
    k32.VirtualQueryEx.restype = ctypes.c_size_t
    h = k32.OpenProcess(0x0400, False, pid)
    if not h:
        return {"error": "OpenProcess failed"}
    try:
        addr = 0
        mbi = _MEMORY_BASIC_INFORMATION()
        by_type: Counter[str] = Counter()
        large_private_mb: list[float] = []
        while k32.VirtualQueryEx(h, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi)):
            if mbi.State == 0x1000:  # MEM_COMMIT
                tname = {0x20000: "private", 0x40000: "mapped", 0x1000000: "image"}.get(mbi.Type, str(mbi.Type))
                by_type[tname] += mbi.RegionSize
                if mbi.Type == 0x20000 and mbi.RegionSize >= 1024 * 1024:
                    large_private_mb.append(round(mbi.RegionSize / (1024 * 1024), 2))
            nxt = (mbi.BaseAddress or 0) + mbi.RegionSize
            if nxt <= addr:
                break
            addr = nxt
        large_private_mb.sort(reverse=True)
        return {
            "private_mb": round(by_type["private"] / (1024 * 1024), 1),
            "mapped_mb": round(by_type["mapped"] / (1024 * 1024), 1),
            "image_mb": round(by_type["image"] / (1024 * 1024), 1),
            "large_private_regions_mb": large_private_mb[:12],
            "large_private_count": len(large_private_mb),
        }
    finally:
        k32.CloseHandle(h)


def collect(sample_seconds: float, include_regions: bool) -> dict[str, Any]:
    all_procs = _query_processes()
    roots: set[int] = set()
    for p in all_procs:
        name = (p.get("Name") or "").lower()
        cmd = (p.get("CommandLine") or "").lower()
        if name in ROOT_NAMES or ("ai.transfer.manager" in cmd and name == "msedgewebview2.exe"):
            roots.add(int(p["ProcessId"]))
        elif name == "node.exe" and any(h in cmd for h in ("n:\\transfer\\node_modules", "n:/transfer/node_modules")):
            roots.add(int(p["ProcessId"]))

    included = set(roots)
    changed = True
    while changed:
        changed = False
        for p in all_procs:
            pid = int(p["ProcessId"])
            ppid = int(p["ParentProcessId"])
            if pid not in included and ppid in included:
                included.add(pid)
                changed = True

    tree = [p for p in all_procs if int(p["ProcessId"]) in included]
    pids = [int(p["ProcessId"]) for p in tree]
    cpu0 = _sample_cpu_ms(pids) if sample_seconds > 0 else {}
    if sample_seconds > 0 and pids:
        time.sleep(sample_seconds)
    cpu1 = _sample_cpu_ms(pids) if sample_seconds > 0 else {}

    rows: list[dict[str, Any]] = []
    app_ws = app_priv = dev_ws = dev_priv = 0.0
    gpu_cpu = 0.0
    plugin_workers = 0
    for p in tree:
        pid = int(p["ProcessId"])
        name = str(p.get("Name") or "")
        cmd = str(p.get("CommandLine") or "")
        role = _classify(name, cmd)
        ws, priv, peak_priv = _memory_details(pid)
        if ws == 0.0 and priv == 0.0:
            ws = float(p.get("WorkingSetSize") or 0) / (1024 * 1024)
            priv = float(p.get("PrivatePageCount") or 0) / (1024 * 1024)
        cpu_pct = 0.0
        if sample_seconds > 0 and pid in cpu0 and pid in cpu1:
            cpu_pct = ((cpu1[pid] - cpu0[pid]) / (sample_seconds * 1000.0)) * 100.0
        if role == "dev_tool":
            dev_ws += ws
            dev_priv += priv
        else:
            app_ws += ws
            app_priv += priv
        if role == "webview_gpu":
            gpu_cpu += cpu_pct
        if role == "plugin_worker":
            plugin_workers += 1
        row: dict[str, Any] = {
            "pid": pid,
            "name": name,
            "role": role,
            "ws_mb": round(ws, 1),
            "priv_mb": round(priv, 1),
            "peak_priv_mb": round(peak_priv, 1),
            "cpu_pct": round(cpu_pct, 1),
            "threads": int(p.get("ThreadCount") or 0),
            "handles": int(p.get("HandleCount") or 0),
        }
        if include_regions and role in ("transfer_core", "shell"):
            row["regions"] = _private_regions_summary(pid)
        rows.append(row)

    rows.sort(key=lambda r: (r["role"] == "dev_tool", -r["priv_mb"]))
    return {
        "process_count": len(rows),
        "app_ws_mb": round(app_ws, 1),
        "app_priv_mb": round(app_priv, 1),
        "dev_ws_mb": round(dev_ws, 1),
        "dev_priv_mb": round(dev_priv, 1),
        "gpu_cpu_pct": round(gpu_cpu, 1),
        "plugin_worker_count": plugin_workers,
        "processes": rows,
    }


def main() -> int:
    if sys.platform != "win32":
        print("scripts/measure_ram.py currently supports Windows only.", file=sys.stderr)
        return 1
    parser = argparse.ArgumentParser(description="Measure MossDL RAM and CPU footprint.")
    parser.add_argument("--sample", type=float, default=2.0, help="CPU sample window in seconds.")
    parser.add_argument("--regions", action="store_true", help="Include VirtualQueryEx summary for core/shell.")
    parser.add_argument("--json", action="store_true", help="Emit JSON output.")
    args = parser.parse_args()

    snap = collect(args.sample, args.regions)
    if args.json:
        print(json.dumps(snap, indent=2))
        return 0

    print(
        f"MossDL app: {snap['app_ws_mb']:.1f} MB WS / {snap['app_priv_mb']:.1f} MB Priv | "
        f"GPU CPU: {snap['gpu_cpu_pct']:.1f}% | Plugin workers: {snap['plugin_worker_count']} | "
        f"Dev toolchain: {snap['dev_ws_mb']:.1f} MB WS / {snap['dev_priv_mb']:.1f} MB Priv"
    )
    print(f"{'PID':>7}  {'Role':<18}  {'Name':<22}  {'WS_MB':>6}  {'Priv_MB':>7}  {'Peak_MB':>7}  {'CPU%':>5}")
    for r in snap["processes"]:
        print(
            f"{r['pid']:>7}  {r['role']:<18}  {r['name']:<22}  "
            f"{r['ws_mb']:>6.1f}  {r['priv_mb']:>7.1f}  {r['peak_priv_mb']:>7.1f}  {r['cpu_pct']:>5.1f}"
        )
        if "regions" in r and "private_mb" in r["regions"]:
            reg = r["regions"]
            print(
                f"         regions: priv={reg['private_mb']}MB image={reg['image_mb']}MB "
                f"mapped={reg['mapped_mb']}MB large({reg['large_private_count']})={reg['large_private_regions_mb'][:8]}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

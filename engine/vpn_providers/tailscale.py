"""Tailscale local daemon integration (CLI / status JSON / exit node control)."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from typing import Any


def _find_tailscale() -> str | None:
    exe = shutil.which("tailscale")
    if exe:
        return exe
    candidates = []
    if sys.platform == "win32":
        candidates = [
            r"C:\Program Files\Tailscale\tailscale.exe",
            r"C:\Program Files (x86)\Tailscale\tailscale.exe",
        ]
    elif sys.platform == "darwin":
        candidates = ["/Applications/Tailscale.app/Contents/MacOS/Tailscale", "/usr/local/bin/tailscale"]
    else:
        candidates = ["/usr/bin/tailscale", "/usr/local/bin/tailscale"]
    return next((p for p in candidates if os.path.isfile(p)), None)


def _run(args: list[str], timeout: float = 8.0) -> subprocess.CompletedProcess[str]:
    from ..platform import host_subprocess_env
    exe = _find_tailscale()
    if not exe:
        raise RuntimeError("Tailscale CLI not found. Install Tailscale from tailscale.com first.")
    return subprocess.run(
        [exe, *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=host_subprocess_env(),
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def status() -> dict[str, Any]:
    exe = _find_tailscale()
    if not exe:
        return {"installed": False, "running": False, "exit_nodes": [], "active_exit_node": None}
    try:
        proc = _run(["status", "--json"], timeout=6.0)
    except subprocess.TimeoutExpired:
        return {
            "installed": True,
            "running": False,
            "error": "Timed out waiting for Tailscale daemon.",
            "exit_nodes": [],
            "active_exit_node": None,
        }
    except OSError as exc:
        return {
            "installed": True,
            "running": False,
            "error": str(exc),
            "exit_nodes": [],
            "active_exit_node": None,
        }
    if proc.returncode != 0:
        return {
            "installed": True,
            "running": False,
            "error": (proc.stderr or proc.stdout or "Tailscale daemon is not running").strip(),
            "exit_nodes": [],
            "active_exit_node": None,
        }
    try:
        data = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as exc:
        return {
            "installed": True,
            "running": False,
            "error": f"Invalid Tailscale status JSON: {exc}",
            "exit_nodes": [],
            "active_exit_node": None,
        }
    backend_state = str(data.get("BackendState") or "")
    exit_status = data.get("ExitNodeStatus") or None
    active_id = exit_status.get("ID") if isinstance(exit_status, dict) else None

    nodes: list[dict[str, Any]] = []
    for _key, peer in (data.get("Peer") or {}).items():
        if not peer.get("ExitNodeOption"):
            continue
        loc = peer.get("Location") or {}
        ips = list(peer.get("TailscaleIPs") or [])
        nodes.append({
            "id": str(peer.get("ID") or ""),
            "name": str(peer.get("HostName") or peer.get("DNSName") or "").rstrip("."),
            "dns_name": str(peer.get("DNSName") or "").rstrip("."),
            "ip": ips[0] if ips else "",
            "online": bool(peer.get("Online", False)),
            "active": bool(peer.get("ExitNode", False)) or (active_id and peer.get("ID") == active_id),
            "country": str(loc.get("Country") or ""),
            "city": str(loc.get("City") or ""),
            "is_mullvad": ".mullvad.ts.net" in str(peer.get("DNSName") or ""),
        })
    nodes.sort(key=lambda n: (not n["active"], not n["online"], n["country"], n["city"], n["name"].lower()))
    return {
        "installed": True,
        "running": backend_state == "Running",
        "backend_state": backend_state,
        "active_exit_node": {
            "id": active_id,
            "online": bool(exit_status.get("Online", False)),
            "ips": list(exit_status.get("TailscaleIPs") or []),
        } if isinstance(exit_status, dict) else None,
        "exit_nodes": nodes,
    }


def set_exit_node(node: str | None, allow_lan: bool = True) -> dict[str, Any]:
    target = (node or "").strip()
    args = ["set", f"--exit-node={target}"]
    if target and allow_lan:
        args.append("--exit-node-allow-lan-access=true")
    proc = _run(args, timeout=10.0)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "Failed to update Tailscale exit node").strip()
        raise RuntimeError(f"Tailscale: {err}")
    return status()

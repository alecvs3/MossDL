"""ExpressVPN headless desktop controller via `expressvpnctl`.

Runs completely silently (CREATE_NO_WINDOW on Windows, `background enable`,
zero UAC prompts on v14+ unified desktop builds). All `expressvpnctl` calls
are strictly serialized through a process-wide Lock to prevent `expressvpn-daemon`
IPC futex deadlocks.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

_CLI_LOCK = threading.Lock()

INSTALL_URLS = {
    "win32": "https://www.expressvpn.com/latest#windows",
    "darwin": "https://www.expressvpn.com/latest#mac",
    "linux": "https://www.expressvpn.com/latest#linux",
}
SETUP_URL = "https://www.expressvpn.com/setup"


def find_cli() -> str | None:
    candidates: list[str] = []
    if sys.platform == "win32":
        candidates = [
            r"C:\Program Files\ExpressVPN\expressvpnctl.exe",
            r"C:\Program Files (x86)\ExpressVPN\expressvpnctl.exe",
            r"C:\Program Files (x86)\ExpressVPN\services\expressvpnctl.exe",
            r"C:\Program Files\ExpressVPN\services\expressvpnctl.exe",
        ]
    elif sys.platform == "darwin":
        candidates = ["/Applications/ExpressVPN.app/Contents/MacOS/expressvpnctl"]
    else:
        candidates = ["/opt/expressvpn/bin/expressvpnctl", "/usr/bin/expressvpnctl"]
    for path in candidates:
        if os.path.isfile(path):
            return path
    return shutil.which("expressvpnctl")


def _run(args: list[str], timeout: float = 10.0) -> tuple[int, str, str]:
    exe = find_cli()
    if not exe:
        raise RuntimeError("ExpressVPN desktop app is not installed.")
    from ..platform import host_subprocess_env
    cmd = [exe, "-t", str(max(4, int(timeout))), *args]
    with _CLI_LOCK:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout + 5.0,
            env=host_subprocess_env(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()


def _parse_status(text: str) -> dict[str, Any]:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    first = lines[0] if lines else ""
    low_all = text.lower()
    daemon_err = any(tok in low_all for tok in ("timed out", "cannot connect", "localsocket", "daemon is not", "daemon inactive"))
    logged_in = (not daemon_err) and ("not logged in" not in low_all) and bool(first)
    connected = logged_in and first.lower().startswith("connected to ")
    region = first[len("Connected to "):].strip() if connected else ""
    protocol = ""
    network_lock = ""
    split_tunnel = ""
    for ln in lines[1:]:
        low = ln.lower()
        if low.startswith("location:") and not region:
            region = ln.split(":", 1)[1].strip()
        elif low.startswith("protocol in use:"):
            protocol = ln.split(":", 1)[1].strip()
        elif low.startswith("network lock:"):
            network_lock = ln.split(":", 1)[1].strip()
        elif low.startswith("split tunnel:"):
            split_tunnel = ln.split(":", 1)[1].strip()
    return {
        "service_running": not daemon_err,
        "logged_in": logged_in,
        "connected": connected,
        "region": region,
        "protocol": protocol,
        "network_lock": network_lock,
        "split_tunnel": split_tunnel,
        "raw": text,
    }


def _auto_install_info() -> dict[str, Any]:
    if sys.platform == "win32" and shutil.which("winget"):
        return {"can_auto_install": True, "install_method": "winget", "install_label": "Install ExpressVPN (winget)"}
    if sys.platform == "darwin" and shutil.which("brew"):
        return {"can_auto_install": True, "install_method": "brew", "install_label": "Install ExpressVPN (Homebrew)"}
    return {"can_auto_install": False, "install_method": None, "install_label": None}


def install_app() -> dict[str, Any]:
    from ..platform import spawn_and_reap
    if sys.platform == "win32" and shutil.which("winget"):
        cmd = [
            "winget", "install", "--id", "ExpressVPN.ExpressVPN", "--exact",
            "--source", "winget", "--accept-package-agreements", "--accept-source-agreements",
        ]
        spawn_and_reap(cmd)
        return {"started": True, "method": "winget"}
    if sys.platform == "darwin" and shutil.which("brew"):
        spawn_and_reap(["brew", "install", "--cask", "expressvpn"])
        return {"started": True, "method": "brew"}
    raise RuntimeError("Automatic install is unavailable on this system; use the direct download link.")


def status(*, include_regions: bool = True, brief: bool = False) -> dict[str, Any]:
    """`brief` skips the two lookups a health check does not use; each one starts the CLI again."""
    exe = find_cli()
    install_url = INSTALL_URLS.get(sys.platform, "https://www.expressvpn.com/latest")
    install_info = _auto_install_info()
    if not exe:
        return {
            "installed": False,
            "service_running": False,
            "logged_in": False,
            "connected": False,
            "install_url": install_url,
            "setup_url": SETUP_URL,
            "regions": [],
            "regions_loading": False,
            **install_info,
        }
    try:
        rc, out, err = _run(["status"], timeout=8.0)
        if rc != 0:
            return {
                "installed": True,
                "service_running": False,
                "cli_path": exe,
                "logged_in": False,
                "connected": False,
                "error": err or out or "ExpressVPN background service is not responding.",
                "install_url": install_url,
                "setup_url": SETUP_URL,
                "regions": [],
                "regions_loading": False,
                **install_info,
            }
        parsed = _parse_status(out)
        smart = ""
        vpn_ip = ""
        pub_ip = ""
        regions: list[str] = []
        if parsed["logged_in"]:
            if not brief:
                _, s_out, _ = _run(["get", "smart"], timeout=6.0)
                smart = s_out.strip()
                _, v_out, _ = _run(["get", "vpnip"], timeout=6.0)
                vpn_ip = "" if v_out.strip().lower() == "unknown" else v_out.strip()
            _, p_out, _ = _run(["get", "pubip"], timeout=6.0)
            pub_ip = "" if p_out.strip().lower() == "unknown" else p_out.strip()
            if include_regions:
                _, r_out, _ = _run(["get", "regions"], timeout=8.0)
                regions = [ln.strip() for ln in r_out.splitlines() if ln.strip() and ln.strip().lower() != "smart"]
        return {
            "installed": True,
            "cli_path": exe,
            "install_url": install_url,
            "setup_url": SETUP_URL,
            "smart_location": smart,
            "vpn_ip": vpn_ip,
            "pub_ip": pub_ip,
            "regions": regions,
            "regions_loading": bool(parsed["logged_in"] and include_regions and not regions),
            **install_info,
            **parsed,
        }
    except Exception as exc:
        return {
            "installed": True,
            "service_running": False,
            "cli_path": exe,
            "logged_in": False,
            "connected": False,
            "error": str(exc),
            "install_url": install_url,
            "setup_url": SETUP_URL,
            "regions": [],
            "regions_loading": False,
            **install_info,
        }


def state() -> dict[str, Any]:
    """Whether and where it is connected, with one start of the CLI; cheap enough to ask every few seconds."""
    if not find_cli():
        return {"installed": False, "logged_in": False, "connected": False, "region": ""}
    try:
        rc, out, err = _run(["status"], timeout=8.0)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        return {"installed": True, "logged_in": False, "connected": False, "region": "", "error": str(exc)}
    parsed = _parse_status(out if rc == 0 else "")
    answer = {"installed": True, **{key: parsed[key] for key in ("logged_in", "connected", "region")}}
    return answer if rc == 0 else {**answer, "error": err or out or f"exit {rc}"}


def login_with_code(activation_code: str) -> dict[str, Any]:
    code = "".join(activation_code.split())
    if not code:
        raise ValueError("ExpressVPN activation code is required")
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile("w", delete=False, suffix=".txt", encoding="utf-8") as fh:
            fh.write(code + "\n")
            tmp_path = fh.name
        rc, out, err = _run(["login", tmp_path], timeout=30.0)
        if rc != 0:
            raise RuntimeError(f"ExpressVPN login failed: {err or out or f'exit {rc}'}")
        _run(["background", "enable"], timeout=8.0)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
    return status()


def logout() -> dict[str, Any]:
    rc, out, err = _run(["logout"], timeout=15.0)
    if rc != 0:
        raise RuntimeError(f"ExpressVPN logout failed: {err or out or f'exit {rc}'}")
    return status()


def connect_saved_with_status(profile_id: str) -> tuple[str | None, dict[str, Any]]:
    """Return (started_region_or_None, status_dict) to avoid a second serial CLI poll."""
    # The setup panel slugs the whole display label. Rotation slugs only the CLI region.
    slug = profile_id.removeprefix("sys-expressvpn-").removeprefix("expressvpn-")
    is_smart = slug == "smart" or slug.startswith("smart-")
    current = status(include_regions=not is_smart)
    if not current.get("logged_in"):
        raise RuntimeError(current.get("error") or "Install ExpressVPN and sign in before connecting.")

    def normalized(name: str) -> str:
        return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")

    if is_smart:
        target = "smart"
    else:
        target = next((r for r in current["regions"] if normalized(r) == slug), None)
        if not target:
            raise RuntimeError(f"ExpressVPN location '{slug}' is unavailable. Refresh the location list.")
    if current["connected"]:
        region = normalized(current["region"])
        if region == normalized(target) or (target == "smart" and region.startswith("smart-")):
            return None, current
    result = connect(target)
    if not result.get("connected"):
        raise RuntimeError(result.get("error") or "ExpressVPN did not confirm the connection.")
    return result["region"], result


def connect_saved(profile_id: str) -> str | None:
    """Return the region started here, or None for an existing connection."""
    started, _ = connect_saved_with_status(profile_id)
    return started


def connect(region: str | None = None) -> dict[str, Any]:
    target = (region or "smart").strip() or "smart"
    # Ensure headless background mode is enabled so GUI doesn't need to be open.
    _run(["background", "enable"], timeout=8.0)
    rc, out, err = _run(["connect", target], timeout=30.0)
    if rc != 0:
        msg = err or out or f"exit {rc}"
        if "access is denied" in msg.lower():
            raise RuntimeError("ExpressVPN requires elevated permissions on this machine. Switch regions in the ExpressVPN app or run background mode.")
        raise RuntimeError(f"ExpressVPN connect failed: {msg}")
    # Poll briefly until Connected (max 20s).
    deadline = time.time() + 20.0
    while time.time() < deadline:
        _, state, _ = _run(["get", "connectionstate"], timeout=6.0)
        if state.strip().lower() == "connected":
            break
        time.sleep(1.5)
    return status()


def disconnect() -> dict[str, Any]:
    rc, out, err = _run(["disconnect"], timeout=15.0)
    if rc != 0:
        raise RuntimeError(f"ExpressVPN disconnect failed: {err or out or f'exit {rc}'}")
    return status()

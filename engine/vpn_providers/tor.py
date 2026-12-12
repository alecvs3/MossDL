"""Tor Onion Proxy auto-detection & SOCKS5h stream-isolation circuit rotation."""
from __future__ import annotations

import secrets
import socket
from typing import Any

TOR_CANDIDATES = (
    (9150, "Tor Browser (9150)"),
    (9050, "Tor Daemon (9050)"),
)


def _port_open(port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False


def detect() -> list[dict[str, Any]]:
    """Probe local Tor Browser (9150) and system Tor daemon (9050) ports."""
    found: list[dict[str, Any]] = []
    for port, label in TOR_CANDIDATES:
        found.append({
            "port": port,
            "label": label,
            "endpoint": f"socks5://127.0.0.1:{port}",
            "running": _port_open(port),
        })
    return found


def new_isolation_credential() -> str:
    """Return a fresh `user:pass` pair for Tor `IsolateSOCKSAuth` circuit rotation."""
    nonce = secrets.token_hex(8)
    return f"mossdl-{nonce}:rot"

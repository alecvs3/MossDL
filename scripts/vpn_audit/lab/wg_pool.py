"""Manages real wg-test-peer processes and isolated EngineService instances."""
from __future__ import annotations

import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from engine import route_http
from engine.rust_session import find_transfer_core
from engine.secrets import InMemorySecretBackend, SecretManager
from engine.service import EngineService

from ..runner import ROOT


def find_wg_test_peer() -> Path | None:
    name = "wg-test-peer.exe" if os.name == "nt" else "wg-test-peer"
    for profile in ("release", "debug"):
        p = ROOT / "src-tauri" / "target" / profile / name
        if p.is_file():
            return p
    return None


def binaries_available() -> bool:
    return find_transfer_core() is not None and find_wg_test_peer() is not None


class WgTestPeer:
    """One live loopback WireGuard server (boringtun + smoltcp + test.internal DNS)."""

    def __init__(self, timeout: float = 15.0) -> None:
        binary = find_wg_test_peer()
        if binary is None:
            raise RuntimeError("wg-test-peer binary not built")
        self.proc = subprocess.Popen(
            [str(binary)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        with ThreadPoolExecutor(max_workers=1) as pool:
            line = pool.submit(self.proc.stdout.readline).result(timeout=timeout)
        if not line:
            self.close()
            raise RuntimeError("wg-test-peer exited without emitting config")
        self.conf: str = json.loads(line)["conf"]

    def close(self) -> None:
        for stream in (self.proc.stdin, self.proc.stdout):
            try:
                if stream:
                    stream.close()
            except OSError:
                pass
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=3)

    def __enter__(self) -> "WgTestPeer":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


class IsolatedService:
    """Isolated EngineService with TemporaryDirectory and InMemorySecretBackend."""

    def __init__(self) -> None:
        self._tmp = TemporaryDirectory(ignore_cleanup_errors=True)
        self.service = EngineService(self._tmp.name)
        self.service.secrets = SecretManager(InMemorySecretBackend())
        route_http.set_active_route("direct", None)

    def activate(self, route_id: str) -> None:
        self.service.dispatch("ui_settings_update", {"settings": {"routes": {"activeLocation": route_id}}})

    def wait_connected(self, timeout: float = 15.0) -> str | None:
        deadline = time.monotonic() + timeout
        while True:
            try:
                return route_http.active_proxy()
            except route_http.RouteUnavailable as exc:
                if "connecting" not in str(exc) or time.monotonic() > deadline:
                    raise
                time.sleep(0.05)

    def close(self) -> None:
        try:
            route_http.set_active_route("direct", None)
        except Exception:
            pass
        try:
            self.service.close()
        finally:
            self._tmp.cleanup()

    def __enter__(self) -> "IsolatedService":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

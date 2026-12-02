"""Lightweight UDP fault-injection relay in front of wg-test-peer."""
from __future__ import annotations

import re
import socket
import threading
import time
from typing import Any


class UdpFaultProxy:
    """Forwards UDP datagrams between transfer-core and wg-test-peer with toggleable faults."""

    def __init__(self, target_host: str, target_port: int, *, blackhole: bool = False, delay_ms: float = 0.0) -> None:
        self.target = (target_host, target_port)
        self.blackhole = blackhole
        self.delay_ms = delay_ms
        self._stop = threading.Event()
        self._front = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._front.bind(("127.0.0.1", 0))
        self._front.settimeout(0.1)
        self._back = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._back.bind(("127.0.0.1", 0))
        self._back.settimeout(0.1)
        self.port: int = self._front.getsockname()[1]
        self._client_addr: tuple[str, int] | None = None
        self.packets_c2s = 0
        self.packets_s2c = 0
        self._t1 = threading.Thread(target=self._pump_c2s, daemon=True)
        self._t2 = threading.Thread(target=self._pump_s2c, daemon=True)
        self._t1.start()
        self._t2.start()

    @property
    def endpoint(self) -> str:
        return f"127.0.0.1:{self.port}"

    def rewrite_conf(self, conf_text: str) -> str:
        return re.sub(r"(?m)^Endpoint\s*=\s*.*$", f"Endpoint = {self.endpoint}", conf_text)

    def _pump_c2s(self) -> None:
        while not self._stop.is_set():
            try:
                data, addr = self._front.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            self._client_addr = addr
            self.packets_c2s += 1
            if self.blackhole:
                continue
            if self.delay_ms > 0:
                time.sleep(self.delay_ms / 1000.0)
            try:
                self._back.sendto(data, self.target)
            except OSError:
                break

    def _pump_s2c(self) -> None:
        while not self._stop.is_set():
            try:
                data, _ = self._back.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            self.packets_s2c += 1
            if self.blackhole or self._client_addr is None:
                continue
            try:
                self._front.sendto(data, self._client_addr)
            except OSError:
                break

    def close(self) -> None:
        self._stop.set()
        for s in (self._front, self._back):
            try:
                s.close()
            except OSError:
                pass

    def __enter__(self) -> "UdpFaultProxy":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

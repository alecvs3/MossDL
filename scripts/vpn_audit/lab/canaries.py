"""Direct-leak HTTP server, DNS-leak getaddrinfo trap, and env-proxy poisoner."""
from __future__ import annotations

import os
import socket
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Iterator


class LocalTargetServer:
    """Fast loopback HTTP server serving /ip, /small, /bulk (Range-capable), and /canary."""

    def __init__(self, *, ip_label: str = "127.0.0.1", bulk_size: int = 2 * 1024 * 1024) -> None:
        self.ip_label = ip_label
        self.bulk_size = bulk_size
        self.bulk_payload = (b"MOSSDL_AUDIT_0123456789ABCDEF" * ((bulk_size // 29) + 1))[:bulk_size]
        self.hits: list[dict[str, Any]] = []
        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def _serve(self, head_only: bool = False) -> None:
                parent.hits.append({"method": self.command, "path": self.path, "headers": dict(self.headers)})
                if self.path.startswith("/ip"):
                    body = f'{{"ip":"{parent.ip_label}"}}'.encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if not head_only:
                        self.wfile.write(body)
                    return
                if self.path.startswith("/bulk"):
                    rng = self.headers.get("Range")
                    if rng and rng.startswith("bytes="):
                        s_str, _, e_str = rng[6:].partition("-")
                        start = int(s_str) if s_str else 0
                        end = min(int(e_str), parent.bulk_size - 1) if e_str else parent.bulk_size - 1
                        chunk = parent.bulk_payload[start : end + 1]
                        self.send_response(206)
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Content-Range", f"bytes {start}-{end}/{parent.bulk_size}")
                        self.send_header("Content-Length", str(len(chunk)))
                        self.send_header("Connection", "close")
                        self.end_headers()
                        if not head_only:
                            self.wfile.write(chunk)
                        return
                    self.send_response(200)
                    self.send_header("Accept-Ranges", "bytes")
                    self.send_header("Content-Length", str(parent.bulk_size))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if not head_only:
                        self.wfile.write(parent.bulk_payload)
                    return
                body = b"ok-audit"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Connection", "close")
                self.end_headers()
                if not head_only:
                    self.wfile.write(body)

            def do_GET(self) -> None:
                self._serve(head_only=False)

            def do_HEAD(self) -> None:
                self._serve(head_only=True)

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port: int = self._srv.server_address[1]
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()

    def __enter__(self) -> "LocalTargetServer":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


@contextmanager
def dns_leak_trap(forbidden_hosts: set[str]) -> Iterator[list[str]]:
    """Records any local socket.getaddrinfo lookup for hostnames that MUST resolve remotely."""
    leaked: list[str] = []
    orig = socket.getaddrinfo

    def hooked(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(host, str) and host.lower() in forbidden_hosts:
            leaked.append(host.lower())
        return orig(host, port, *args, **kwargs)

    socket.getaddrinfo = hooked  # type: ignore[assignment]
    try:
        yield leaked
    finally:
        socket.getaddrinfo = orig  # type: ignore[assignment]


@contextmanager
def poisoned_env_proxies(trap_url: str = "http://127.0.0.1:1") -> Iterator[None]:
    """Sets HTTP_PROXY/HTTPS_PROXY/ALL_PROXY to a dead trap to verify route isolation."""
    keys = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
    prev = {k: os.environ.get(k) for k in keys}
    for k in keys:
        os.environ[k] = trap_url
    try:
        yield
    finally:
        for k, v in prev.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

"""Hardened local Click'N'Load (CNL / CNL2) HTTP listener on 127.0.0.1:9666."""

from __future__ import annotations

import errno
import hashlib
import json
import socket
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from email.parser import BytesParser
from email.policy import default as email_default_policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable
from urllib.parse import parse_qs, urlsplit

from .cnl_crypto import (
    CnlCryptoError,
    decrypt_cnl2,
    extract_safe_urls,
    parse_passwords,
    sanitize_http_url,
    sanitize_package_name,
)
from .telemetry import telemetry_bus

DEFAULT_CNL_HOST = "127.0.0.1"
DEFAULT_CNL_PORT = 9666
MAX_BODY_BYTES = 1024 * 1024
MAX_CONCURRENT_REQUESTS = 8
SOCKET_TIMEOUT_SECONDS = 5.0
RATE_LIMIT_WINDOW_SECONDS = 60.0
RATE_LIMIT_MAX_POSTS = 15
DEDUPE_TTL_SECONDS = 10.0
_WIN_EADDRINUSE = 10048


@dataclass(frozen=True)
class CnlBatch:
    urls: tuple[str, ...]
    package: str | None
    origin: str | None
    source_url: str | None
    referrer: str | None
    passwords: tuple[str, ...]
    protocol: str
    skipped_urls: int = 0


def _is_addr_in_use(exc: OSError) -> bool:
    return exc.errno in {errno.EADDRINUSE, _WIN_EADDRINUSE} or getattr(exc, "winerror", None) == _WIN_EADDRINUSE


def _parse_form_fields(content_type: str, body: bytes) -> dict[str, list[str]]:
    ctype = (content_type or "").split(";", 1)[0].strip().lower()
    if ctype == "multipart/form-data":
        raw_msg = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1", errors="ignore") + body
        msg = BytesParser(policy=email_default_policy).parsebytes(raw_msg)
        fields: dict[str, list[str]] = {}
        if msg.is_multipart():
            for part in msg.iter_parts():
                name = part.get_param("name", header="content-disposition")
                if not name:
                    continue
                payload = part.get_payload(decode=True) or b""
                fields.setdefault(str(name), []).append(payload.decode("utf-8", errors="replace"))
        return fields
    text = body.decode("utf-8", errors="replace")
    return parse_qs(text, keep_blank_values=True)


class _ExclusiveThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"

    def server_bind(self) -> None:
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        if self.address_family == socket.AF_INET6:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
        super().server_bind()


class _ExclusiveIPv6HTTPServer(_ExclusiveThreadingHTTPServer):
    address_family = socket.AF_INET6


class ClickNLoadServer:
    """Thread-safe local Click'N'Load listener managed by EngineService."""

    def __init__(
        self,
        on_batch: Callable[[CnlBatch], Any],
        *,
        host: str = DEFAULT_CNL_HOST,
        port: int = DEFAULT_CNL_PORT,
    ) -> None:
        self._on_batch = on_batch
        self._host = host
        self._port = int(port)
        self._lock = threading.Lock()
        self._semaphore = threading.BoundedSemaphore(MAX_CONCURRENT_REQUESTS)
        self._servers: list[_ExclusiveThreadingHTTPServer] = []
        self._threads: list[threading.Thread] = []
        self._running = False
        self._enabled = False
        self._state = "stopped"
        self._last_error: str | None = None
        self._bound_port: int = self._port
        self._ipv6_bound = False
        self._received_batches = 0
        self._received_links = 0
        self._post_times: deque[float] = deque()
        self._dedupe: dict[str, float] = {}

    @property
    def bound_port(self) -> int:
        return self._bound_port

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "enabled": self._enabled,
                "running": self._running,
                "state": self._state,
                "host": self._host,
                "port": self._bound_port,
                "ipv6": self._ipv6_bound,
                "error": self._last_error,
                "received_batches": self._received_batches,
                "received_links": self._received_links,
            }

    def start(self) -> dict[str, Any]:
        with self._lock:
            self._enabled = True
            if self._running:
                return self._status_unlocked()
            handler_cls = self._build_handler()
            try:
                v4 = _ExclusiveThreadingHTTPServer((self._host, self._port), handler_cls)
            except OSError as exc:
                in_use = _is_addr_in_use(exc)
                self._running = False
                self._state = "port_in_use" if in_use else "error"
                self._last_error = (
                    f"Port {self._port} is already in use (another downloader may be listening)"
                    if in_use
                    else str(exc)
                )
                telemetry_bus.record(
                    level="WARN",
                    subsystem="engine:cnl",
                    message="[CNL_BIND_FAILED] Click'N'Load listener could not bind loopback port",
                    context={"host": self._host, "port": self._port, "state": self._state, "errno": exc.errno},
                )
                return self._status_unlocked()
            self._bound_port = int(v4.server_address[1])
            servers: list[_ExclusiveThreadingHTTPServer] = [v4]
            self._ipv6_bound = False
            if self._host == "127.0.0.1" and self._port != 0:
                try:
                    v6 = _ExclusiveIPv6HTTPServer(("::1", self._bound_port), handler_cls)
                    servers.append(v6)
                    self._ipv6_bound = True
                except OSError:
                    self._ipv6_bound = False
            self._servers = servers
            self._threads = []
            for idx, srv in enumerate(servers):
                t = threading.Thread(
                    target=srv.serve_forever,
                    kwargs={"poll_interval": 0.25},
                    daemon=True,
                    name=f"cnl-http-listener-{idx}",
                )
                t.start()
                self._threads.append(t)
            self._running = True
            self._state = "listening"
            self._last_error = None
            telemetry_bus.record(
                level="INFO",
                subsystem="engine:cnl",
                message="Click'N'Load listener started",
                context={"host": self._host, "port": self._bound_port, "ipv6": self._ipv6_bound},
            )
            return self._status_unlocked()

    def stop(self) -> None:
        with self._lock:
            self._enabled = False
            servers = list(self._servers)
            threads = list(self._threads)
            self._servers.clear()
            self._threads.clear()
            self._running = False
            self._ipv6_bound = False
            self._state = "stopped"
            self._last_error = None
        for srv in servers:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass
        for t in threads:
            t.join(timeout=1.5)

    def _status_unlocked(self) -> dict[str, Any]:
        return {
            "enabled": self._enabled,
            "running": self._running,
            "state": self._state,
            "host": self._host,
            "port": self._bound_port,
            "ipv6": self._ipv6_bound,
            "error": self._last_error,
            "received_batches": self._received_batches,
            "received_links": self._received_links,
        }

    def _allowed_hosts(self) -> set[str]:
        p = self._bound_port
        return {f"127.0.0.1:{p}", f"localhost:{p}", f"[::1]:{p}"}

    def _check_rate_limit(self) -> bool:
        now = time.monotonic()
        with self._lock:
            while self._post_times and now - self._post_times[0] > RATE_LIMIT_WINDOW_SECONDS:
                self._post_times.popleft()
            if len(self._post_times) >= RATE_LIMIT_MAX_POSTS:
                return False
            self._post_times.append(now)
            return True

    def _is_duplicate(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            expired = [k for k, ts in self._dedupe.items() if now - ts > DEDUPE_TTL_SECONDS]
            for k in expired:
                self._dedupe.pop(k, None)
            if key in self._dedupe:
                return True
            self._dedupe[key] = now
            return False

    def _record_delivery(self, link_count: int) -> None:
        with self._lock:
            self._received_batches += 1
            self._received_links += link_count

    def _build_handler(self) -> type[BaseHTTPRequestHandler]:
        parent = self

        class _CnlHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = SOCKET_TIMEOUT_SECONDS

            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send_common_headers(self) -> None:
                origin = (self.headers.get("Origin") or "").strip()
                self.send_header("Access-Control-Allow-Origin", origin if origin else "*")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Requested-With")
                self.send_header("Access-Control-Allow-Private-Network", "true")
                self.send_header("Access-Control-Max-Age", "600")
                self.send_header("Cross-Origin-Resource-Policy", "cross-origin")
                self.send_header("Vary", "Origin, Access-Control-Request-Private-Network")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Connection", "close")

            def _reply(self, status: int, body: bytes, content_type: str = "text/plain; charset=utf-8") -> None:
                self.send_response(status)
                self._send_common_headers()
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if body:
                    self.wfile.write(body)

            def _validate_host(self) -> bool:
                hosts = self.headers.get_all("Host") or []
                if len(hosts) != 1 or hosts[0].strip().lower() not in parent._allowed_hosts():
                    telemetry_bus.record(
                        level="WARN",
                        subsystem="engine:cnl",
                        message="[CNL_HOST_REJECTED] Rejected CNL request with disallowed Host header",
                        context={"host_count": len(hosts), "host": (hosts[0][:64] if hosts else "")},
                    )
                    self._reply(403, b"forbidden\r\n")
                    return False
                return True

            def _with_slot(self, fn: Callable[[], None]) -> None:
                if not parent._semaphore.acquire(blocking=False):
                    self._reply(503, b"busy\r\n")
                    return
                try:
                    if not self._validate_host():
                        return
                    fn()
                finally:
                    parent._semaphore.release()

            def do_OPTIONS(self) -> None:
                self._with_slot(lambda: self._reply(204, b""))

            def do_GET(self) -> None:
                self._with_slot(self._handle_get)

            def do_POST(self) -> None:
                self._with_slot(self._handle_post)

            def _handle_get(self) -> None:
                path = urlsplit(self.path).path.lower()
                if path == "/jdcheck.js":
                    self._reply(200, b"jdownloader=true;\r\nvar version='43307';\r\n", "application/javascript; charset=utf-8")
                elif path == "/jdcheckjson":
                    payload = json.dumps({"version": "43307", "deviceId": "mossdl", "name": "MossDL"}).encode("utf-8")
                    self._reply(200, payload, "application/json; charset=utf-8")
                elif path in {"/flash", "/flash/"}:
                    self._reply(200, b"JDownloader\r\n")
                elif path == "/favicon.ico":
                    self._reply(204, b"")
                elif path.startswith("/flash/add"):
                    self._reply(405, b"method not allowed\r\n")
                else:
                    self._reply(404, b"not found\r\n")

            def _handle_post(self) -> None:
                path = urlsplit(self.path).path.lower()
                if path in {"/flash", "/flash/"}:
                    self._reply(200, b"JDownloader\r\n")
                    return
                if path == "/flash/addcrypted":
                    self._reply(501, b"failed unsupported\r\n")
                    return
                if path not in {"/flash/add", "/flash/addcrypted2"}:
                    self._reply(404, b"not found\r\n")
                    return
                if not parent._check_rate_limit():
                    self._reply(429, b"rate limited\r\n")
                    return
                if (self.headers.get("Transfer-Encoding") or "").strip():
                    self._reply(411, b"length required\r\n")
                    return
                raw_len = (self.headers.get("Content-Length") or "").strip()
                try:
                    length = int(raw_len)
                except ValueError:
                    self._reply(411, b"length required\r\n")
                    return
                if length < 0 or length > MAX_BODY_BYTES:
                    self._reply(413, b"payload too large\r\n")
                    return
                body = self.rfile.read(length) if length else b""
                fields = _parse_form_fields(self.headers.get("Content-Type", ""), body)
                first = lambda key: (fields.get(key) or [""])[0]
                protocol = "cnl2" if path == "/flash/addcrypted2" else "cnl1"
                try:
                    if protocol == "cnl2":
                        raw_text = decrypt_cnl2(first("crypted"), jk=first("jk") or None, k=first("k") or None)
                    else:
                        raw_text = first("urls")
                except CnlCryptoError as exc:
                    telemetry_bus.record(
                        level="WARN",
                        subsystem="engine:cnl",
                        message="[CNL_DECODE_FAILED] Failed to decode Click'N'Load payload",
                        context={"protocol": protocol, "reason": str(exc)[:120]},
                    )
                    self._reply(400, b"failed\r\n")
                    return
                urls, skipped = extract_safe_urls(raw_text)
                if not urls:
                    self._reply(400, b"failed no valid urls\r\n")
                    return
                package = sanitize_package_name(first("package"))
                header_origin = sanitize_http_url(self.headers.get("Origin")) or sanitize_http_url(self.headers.get("Referer"))
                source_url = sanitize_http_url(first("source")) or sanitize_http_url(first("referer"))
                referrer = source_url or header_origin
                pw_values = list(fields.get("passwords") or []) + list(fields.get("passwords[]") or [])
                passwords = tuple(parse_passwords(pw_values))
                dedupe_key = hashlib.sha256(
                    (f"{header_origin or ''}\0{package or ''}\0" + "\n".join(sorted(urls))).encode("utf-8")
                ).hexdigest()
                if parent._is_duplicate(dedupe_key):
                    self._reply(200, b"success\r\n")
                    return
                batch = CnlBatch(
                    urls=tuple(urls),
                    package=package,
                    origin=header_origin,
                    source_url=source_url,
                    referrer=referrer,
                    passwords=passwords,
                    protocol=protocol,
                    skipped_urls=skipped,
                )
                try:
                    parent._on_batch(batch)
                except Exception as exc:
                    telemetry_bus.record(
                        level="ERROR",
                        subsystem="engine:cnl",
                        message="[CNL_INTAKE_FAILED] Failed to stage Click'N'Load batch",
                        context={"protocol": protocol, "url_count": len(urls), "error": str(exc)[:200]},
                    )
                    self._reply(500, b"failed\r\n")
                    return
                parent._record_delivery(len(urls))
                self._reply(200, b"success\r\n")

        return _CnlHandler

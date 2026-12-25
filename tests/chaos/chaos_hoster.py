"""Programmable local HTTP/1.1 origin and forward proxy servers for Chaos tests."""

from __future__ import annotations

import http.client
import http.server
import socket
import struct
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ChaosRouteSpec:
    body: bytes = b""
    content_type: str = "application/octet-stream"
    etag: str | None = None
    last_modified: str | None = None
    accept_ranges: bool = True
    status: int | None = None
    headers: dict[str, str] = field(default_factory=dict)
    chunk_size: int = 65536
    chunk_delay: float = 0.0
    drip_after_bytes: int | None = None
    drip_delay: float = 0.12
    drip_chunk: int = 4096
    rst_on_attempt: int | None = None
    sequence: list[tuple[int, dict[str, str], bytes]] | None = None
    expired: bool = False
    expired_status: int = 410


def _parse_range(header: str, total: int) -> tuple[int, int] | None:
    if not header or not header.startswith("bytes="):
        return None
    spec = header[len("bytes="):].split(",", 1)[0].strip()
    if "-" not in spec:
        return None
    start_s, end_s = spec.split("-", 1)
    start = int(start_s) if start_s else 0
    end = int(end_s) if end_s else total - 1
    if start >= total or end < start:
        return None
    return start, min(end, total - 1)


def _send_tcp_rst(sock: socket.socket) -> None:
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


class ChaosHoster:
    """Programmable local HTTP/1.1 origin server."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._routes: dict[str, ChaosRouteSpec] = {}
        self._attempts: dict[str, int] = {}
        self.requests: list[dict[str, Any]] = []
        self.set_route("/health", ChaosRouteSpec(body=b'{"ip":"10.0.0.1"}', content_type="application/json"))
        self.set_route("/mega-api", ChaosRouteSpec(body=b"[-17]", content_type="application/json"))
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args: object) -> None:
                return

            def _lookup(self) -> tuple[str, ChaosRouteSpec | None, int]:
                path = self.path.split("?", 1)[0]
                with outer._lock:
                    spec = outer._routes.get(path)
                    count = outer._attempts.get(path, 0) + 1
                    if self.command == "GET":
                        outer._attempts[path] = count
                    outer.requests.append({"method": self.command, "path": path, "range": self.headers.get("Range"), "attempt": count})
                return path, spec, count

            def _write_headers(self, code: int, spec: ChaosRouteSpec, length: int,
                               extra: dict[str, str] | None = None) -> None:
                self.send_response(code)
                self.send_header("Content-Type", spec.content_type)
                self.send_header("Content-Length", str(length))
                self.send_header("Accept-Ranges", "bytes" if spec.accept_ranges else "none")
                self.send_header("Connection", "close")
                if spec.etag:
                    self.send_header("ETag", spec.etag)
                if spec.last_modified:
                    self.send_header("Last-Modified", spec.last_modified)
                for k, v in spec.headers.items():
                    self.send_header(k, v)
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()

            def _stream_bytes(self, payload: bytes, spec: ChaosRouteSpec, offset: int) -> None:
                sent = 0
                pos = 0
                total = len(payload)
                while pos < total:
                    dripping = spec.drip_after_bytes is not None and (offset + sent) >= spec.drip_after_bytes
                    step = spec.drip_chunk if dripping else spec.chunk_size
                    delay = spec.drip_delay if dripping else spec.chunk_delay
                    chunk = payload[pos: pos + step]
                    try:
                        self.wfile.write(chunk)
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                        return
                    pos += len(chunk)
                    sent += len(chunk)
                    if delay > 0 and pos < total:
                        time.sleep(delay)

            def do_HEAD(self) -> None:  # noqa: N802
                _path, spec, _count = self._lookup()
                if spec is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    return
                if spec.expired:
                    self._write_headers(spec.expired_status, spec, 0)
                    return
                self._write_headers(spec.status or 200, spec, len(spec.body))

            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                if length > 0:
                    self.rfile.read(length)
                self.do_GET()

            def do_GET(self) -> None:  # noqa: N802
                _path, spec, count = self._lookup()
                if spec is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    return
                if spec.rst_on_attempt is not None and count == spec.rst_on_attempt:
                    _send_tcp_rst(self.connection)
                    self.close_connection = True
                    return
                if spec.expired:
                    self._write_headers(spec.expired_status, spec, 0)
                    return
                if spec.sequence:
                    idx = min(count - 1, len(spec.sequence) - 1)
                    code, hdrs, seq_body = spec.sequence[idx]
                    self._write_headers(code, spec, len(seq_body), hdrs)
                    self._stream_bytes(seq_body, spec, 0)
                    return
                if spec.status and spec.status >= 400:
                    self._write_headers(spec.status, spec, len(spec.body))
                    if spec.body:
                        self._stream_bytes(spec.body, spec, 0)
                    return
                span = _parse_range(self.headers.get("Range", ""), len(spec.body)) if spec.accept_ranges else None
                if span is not None:
                    start, end = span
                    chunk = spec.body[start: end + 1]
                    self._write_headers(206, spec, len(chunk), {"Content-Range": f"bytes {start}-{end}/{len(spec.body)}"})
                    self._stream_bytes(chunk, spec, start)
                    return
                self._write_headers(200, spec, len(spec.body))
                self._stream_bytes(spec.body, spec, 0)

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def set_route(self, path: str, spec: ChaosRouteSpec) -> None:
        with self._lock:
            self._routes[path] = spec

    def expire_route(self, path: str, status: int = 410) -> None:
        with self._lock:
            if path in self._routes:
                self._routes[path].expired = True
                self._routes[path].expired_status = status

    def requests_for(self, prefix: str) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self.requests if str(r.get("path", "")).startswith(prefix)]

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


class ChaosProxy:
    """Forward HTTP proxy with optional HTTP 509 quota injection."""

    def __init__(self, *, inject_509: bool = False, retry_after: int = 120) -> None:
        self.inject_509 = inject_509
        self.retry_after = retry_after
        self._lock = threading.Lock()
        self.request_count = 0
        self.non_health_count = 0
        outer = self

        class ProxyHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args: object) -> None:
                return

            def _relay(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path or "/"
                if parsed.query:
                    path += "?" + parsed.query
                is_health = parsed.path.rstrip("/") == "/health"
                with outer._lock:
                    outer.request_count += 1
                    if not is_health:
                        outer.non_health_count += 1
                if outer.inject_509 and not is_health:
                    self.send_response(509, "Bandwidth Limit Exceeded")
                    if outer.retry_after and outer.retry_after > 0:
                        self.send_header("X-MEGA-Time-Left", str(outer.retry_after))
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    return
                host = parsed.hostname or "127.0.0.1"
                port = parsed.port or 80
                fwd_headers = {
                    k: v for k, v in self.headers.items()
                    if k.lower() not in {"proxy-connection", "connection", "keep-alive", "host"}
                }
                fwd_headers["Connection"] = "close"
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length > 0 else None
                conn = http.client.HTTPConnection(host, port, timeout=15.0)
                try:
                    conn.request(self.command, path, body=body, headers=fwd_headers)
                    resp = conn.getresponse()
                    self.send_response(resp.status, resp.reason)
                    for hk, hv in resp.getheaders():
                        if hk.lower() not in {"transfer-encoding", "connection"}:
                            self.send_header(hk, hv)
                    self.send_header("Connection", "close")
                    self.end_headers()
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        try:
                            self.wfile.write(chunk)
                            self.wfile.flush()
                        except (BrokenPipeError, ConnectionResetError, OSError):
                            break
                finally:
                    conn.close()

            def do_GET(self) -> None:  # noqa: N802
                self._relay()

            def do_HEAD(self) -> None:  # noqa: N802
                self._relay()

            def do_POST(self) -> None:  # noqa: N802
                self._relay()

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), ProxyHandler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

"""Real local HTTP proxy and SOCKS5 proxy servers (auth, no-auth, remote-DNS logging)."""
from __future__ import annotations

import base64
import select
import socket
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit


def _relay(a: socket.socket, b: socket.socket) -> None:
    try:
        while True:
            r, _, _ = select.select([a, b], [], [], 5.0)
            if not r:
                break
            for s in r:
                data = s.recv(65536)
                if not data:
                    return
                (b if s is a else a).sendall(data)
    except OSError:
        pass


class LocalHttpProxy:
    """Real HTTP proxy supporting GET/HEAD forwarding, CONNECT tunneling, and Basic auth."""

    def __init__(self, *, auth: tuple[str, str] | None = None, force_status: int | None = None) -> None:
        self.auth = auth
        self.force_status = force_status
        self.requests: list[dict[str, Any]] = []
        parent = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def _check_auth(self) -> bool:
                if parent.auth is None:
                    return True
                hdr = self.headers.get("Proxy-Authorization", "")
                if not hdr.startswith("Basic "):
                    self.send_response(407, "Proxy Authentication Required")
                    self.send_header("Proxy-Authenticate", 'Basic realm="audit"')
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return False
                try:
                    decoded = base64.b64decode(hdr[6:].strip()).decode("utf-8")
                except Exception:
                    decoded = ""
                expected = f"{parent.auth[0]}:{parent.auth[1]}"
                if decoded != expected:
                    self.send_response(407, "Proxy Authentication Required")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return False
                return True

            def _forward(self) -> None:
                if not self._check_auth():
                    return
                if parent.force_status is not None:
                    self.send_response(parent.force_status)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                parsed = urlsplit(self.path)
                host = parsed.hostname or "127.0.0.1"
                port = parsed.port or 80
                target_path = parsed.path or "/"
                if parsed.query:
                    target_path += f"?{parsed.query}"
                parent.requests.append({"method": self.command, "host": host, "port": port, "path": target_path})
                with socket.create_connection((host, port), timeout=5.0) as up:
                    req = f"{self.command} {target_path} HTTP/1.1\r\nHost: {host}:{port}\r\nConnection: close\r\n\r\n"
                    up.sendall(req.encode("utf-8"))
                    chunks = []
                    while True:
                        buf = up.recv(65536)
                        if not buf:
                            break
                        chunks.append(buf)
                raw = b"".join(chunks)
                self.wfile.write(raw)

            do_GET = _forward
            do_HEAD = _forward

            def do_CONNECT(self) -> None:
                if not self._check_auth():
                    return
                host, _, port_s = self.path.rpartition(":")
                port = int(port_s or "443")
                parent.requests.append({"method": "CONNECT", "host": host, "port": port})
                try:
                    up = socket.create_connection((host, port), timeout=5.0)
                except OSError:
                    self.send_response(502, "Bad Gateway")
                    self.end_headers()
                    return
                self.wfile.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                self.wfile.flush()
                with up:
                    _relay(self.connection, up)

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port: int = self._srv.server_address[1]
        self._thread = threading.Thread(target=self._srv.serve_forever, daemon=True)
        self._thread.start()

    @property
    def endpoint(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def close(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()

    def __enter__(self) -> "LocalHttpProxy":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


class LocalSocks5Proxy:
    """Real SOCKS5 proxy supporting no-auth, username/password auth, and synthetic remote DNS."""

    def __init__(self, *, auth: tuple[str, str] | None = None, virtual_hosts: dict[str, str] | None = None) -> None:
        self.auth = auth
        self.virtual_hosts = dict(virtual_hosts or {})
        self.connections: list[dict[str, Any]] = []
        self._stop = threading.Event()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(64)
        self._sock.settimeout(0.2)
        self.port: int = self._sock.getsockname()[1]
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    @property
    def endpoint(self) -> str:
        return f"socks5://127.0.0.1:{self.port}"

    def _recv_exact(self, conn: socket.socket, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = conn.recv(n - len(buf))
            if not chunk:
                raise EOFError("client closed")
            buf.extend(chunk)
        return bytes(buf)

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                client, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle, args=(client,), daemon=True).start()

    def _handle(self, client: socket.socket) -> None:
        with client:
            client.settimeout(5.0)
            try:
                ver, nmethods = self._recv_exact(client, 2)
                if ver != 5:
                    return
                methods = self._recv_exact(client, nmethods)
                if self.auth is not None:
                    if 0x02 not in methods:
                        client.sendall(b"\x05\xff")
                        return
                    client.sendall(b"\x05\x02")
                    aver, ulen = self._recv_exact(client, 2)
                    uname = self._recv_exact(client, ulen).decode("utf-8", "replace")
                    plen = self._recv_exact(client, 1)[0]
                    passwd = self._recv_exact(client, plen).decode("utf-8", "replace")
                    if aver != 1 or (uname, passwd) != self.auth:
                        client.sendall(b"\x01\x01")
                        return
                    client.sendall(b"\x01\x00")
                else:
                    if 0x00 not in methods:
                        client.sendall(b"\x05\xff")
                        return
                    client.sendall(b"\x05\x00")

                ver, cmd, _, atyp = self._recv_exact(client, 4)
                if ver != 5 or cmd != 1:
                    client.sendall(b"\x05\x07\x00\x01\x00\x00\x00\x00\x00\x00")
                    return
                if atyp == 1:
                    host = socket.inet_ntoa(self._recv_exact(client, 4))
                    atyp_name = "ipv4"
                elif atyp == 3:
                    dlen = self._recv_exact(client, 1)[0]
                    host = self._recv_exact(client, dlen).decode("utf-8", "replace")
                    atyp_name = "domain"
                else:
                    client.sendall(b"\x05\x08\x00\x01\x00\x00\x00\x00\x00\x00")
                    return
                port = struct.unpack("!H", self._recv_exact(client, 2))[0]
                self.connections.append({"atyp": atyp_name, "host": host, "port": port})
                target_host = self.virtual_hosts.get(host, host)
                try:
                    up = socket.create_connection((target_host, port), timeout=5.0)
                except OSError:
                    client.sendall(b"\x05\x05\x00\x01\x00\x00\x00\x00\x00\x00")
                    return
                client.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01" + struct.pack("!H", port))
                with up:
                    _relay(client, up)
            except Exception:
                return

    def close(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass

    def __enter__(self) -> "LocalSocks5Proxy":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

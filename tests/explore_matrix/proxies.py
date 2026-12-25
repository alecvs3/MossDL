"""Loopback proxies for the connection dimension.

SOCKS5 is the vpn_audit lab server. Its HTTP proxy drops request headers and
POST (cookies and ranges would be lost), so a transparent one is used here.
"""
from __future__ import annotations

import socket
import socketserver
import threading
from urllib.parse import urlsplit

from scripts.vpn_audit.lab.local_proxies import LocalSocks5Proxy, _relay


class ForwardProxy:
    def __init__(self) -> None:
        self.requests = 0
        parent = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = self.request.recv(65536)
                    if not chunk:
                        return
                    data += chunk
                head, _, rest = data.partition(b"\r\n\r\n")
                lines = head.split(b"\r\n")
                method, target, version = lines[0].split(b" ", 2)
                parent.requests += 1
                if method == b"CONNECT":
                    host, _, port = target.decode().rpartition(":")
                    up = socket.create_connection((host, int(port)), timeout=15)
                    self.request.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
                else:
                    url = urlsplit(target.decode())
                    up = socket.create_connection((url.hostname, url.port or 80), timeout=15)
                    path = (url.path or "/") + (f"?{url.query}" if url.query else "")
                    # One request per connection, so every request is seen and counted.
                    kept = [h for h in lines[1:] if not h.lower().startswith((b"proxy-", b"connection:"))]
                    up.sendall(b"\r\n".join([method + b" " + path.encode() + b" " + version, *kept,
                                             b"Connection: close", b"", b""]) + rest)
                with up:
                    _relay(self.request, up)

        class Server(socketserver.ThreadingTCPServer):
            daemon_threads = True

            def handle_error(self, request, client_address):
                pass

        self._server = Server(("127.0.0.1", 0), Handler)
        self.endpoint = f"http://127.0.0.1:{self._server.server_address[1]}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


def start(connection: str):
    """(proxy object or None, route profile dict or None, seen-counter callable)."""
    if connection == "http_proxy":
        proxy = ForwardProxy()
        kind, seen = "http_proxy", lambda: proxy.requests
    elif connection == "socks5":
        proxy = LocalSocks5Proxy()
        kind, seen = "socks5", lambda: len(proxy.connections)
    else:
        return None, None, lambda: 0
    return proxy, {"id": "matrix-route", "kind": kind, "endpoint": proxy.endpoint}, seen

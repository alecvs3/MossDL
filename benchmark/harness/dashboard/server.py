"""HTTP server: 127.0.0.1 only, same-origin only, static files, JSON API and one event stream."""

from __future__ import annotations

import json
import logging
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from . import api, paths
from .paths import BadRequest

log = logging.getLogger("dashboard.http")
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".svg": "image/svg+xml"}
MAX_BODY = 64 * 1024
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # on Windows, reuse would let a second dashboard share the port

    def __init__(self, port: int, allow_concurrent: bool) -> None:
        super().__init__(("127.0.0.1", port), Handler)
        self.allow_concurrent = allow_concurrent
        self.hosts = {f"127.0.0.1:{self.server_port}", f"localhost:{self.server_port}"}


def make_server(port: int, allow_concurrent: bool = False) -> Server:
    """On 127.0.0.1:port. Windows reserves changing port ranges (Hyper-V/WSL) that nobody can bind;
    a port inside one is replaced by the next free candidate. A port in use is an error."""
    for candidate in (port, port + 100, port + 200, port + 1000, 0):
        try:
            return Server(candidate, allow_concurrent)
        except PermissionError as exc:
            log.warning("port %s is reserved by Windows (%s); trying another", candidate, exc)
    raise OSError(f"no usable port near {port}")


class Handler(BaseHTTPRequestHandler):
    server: Server
    protocol_version = "HTTP/1.1"
    server_version, sys_version = "MossDLBench", ""

    def log_message(self, fmt: str, *args) -> None:
        log.debug(fmt, *args)

    # -- guard -------------------------------------------------------------------------
    def _foreign(self, write: bool) -> str | None:
        """Why this request is refused, or None. Stops DNS rebinding (Host) and cross-site calls (Origin)."""
        host, origin = self.headers.get("Host", ""), self.headers.get("Origin")
        if host not in self.server.hosts:
            return f"host {host!r} is not this dashboard"
        if origin is not None and origin not in {f"http://{h}" for h in self.server.hosts}:
            return f"origin {origin!r} is not this dashboard"
        if self.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
            return "cross-site request"
        if write and (origin is None or self.headers.get("Content-Type", "").split(";")[0] != "application/json"):
            return "writes must be same-origin JSON requests"
        return None

    # -- verbs -------------------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        self._handle(write=False)

    def do_POST(self) -> None:  # noqa: N802
        self._handle(write=True)

    def _handle(self, write: bool) -> None:
        refused = self._foreign(write)
        if refused:
            log.warning("refused %s %s: %s", self.command, self.path[:120], refused)
            self.close_connection = True  # an unread body must not be parsed as the next request
            return self._json({"error": refused}, 403)
        url = urlsplit(self.path)
        path, query = unquote(url.path), {k: v[-1] for k, v in parse_qs(url.query).items()}
        try:
            if write:
                self._json(api.post(path, self._body(), self.server.allow_concurrent))
            elif path == "/api/live":
                self._stream(query.get("run") or None)
            elif path.startswith("/api/"):
                kind, data, name = api.get(path, self.server.allow_concurrent)
                self._json(data) if kind == "json" else self._send(data, kind, download=name)
            else:
                self._static(path)
        except BadRequest as exc:
            self._json({"error": str(exc)}, 400)
        except LookupError as exc:
            self.close_connection = write
            self._json({"error": str(exc.args[0]) if exc.args else "not found"}, 404)
        except ConnectionError as exc:
            log.debug("client went away: %s", exc)
            self.close_connection = True
        except Exception as exc:  # last resort: report it instead of dropping the connection
            log.exception("%s %s failed", self.command, path)
            self.close_connection = True
            self._json({"error": f"{type(exc).__name__}: {exc}"}, 500)

    def _body(self) -> object:
        length = self.headers.get("Content-Length", "")
        if not length.isdigit() or int(length) > MAX_BODY:
            self.close_connection = True
            raise BadRequest("missing or oversized request body")
        try:
            return json.loads(self.rfile.read(int(length)))
        except ValueError as exc:
            raise BadRequest(f"not JSON: {exc}") from exc

    # -- responses ---------------------------------------------------------------------
    def _headers(self, status: int, content_type: str, extra: dict | None = None) -> None:
        self.send_response(status)
        for key, value in {"Content-Type": content_type, "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                           "Content-Security-Policy": CSP, "Cross-Origin-Resource-Policy": "same-origin",
                           "Referrer-Policy": "no-referrer", **(extra or {})}.items():
            self.send_header(key, value)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()

    def _send(self, body: bytes, content_type: str, status: int = 200, download: str | None = None) -> None:
        extra = {"Content-Length": str(len(body))}
        if download:
            extra["Content-Disposition"] = f'attachment; filename="{download}"'
        self._headers(status, content_type, extra)
        self.wfile.write(body)

    def _json(self, data: object, status: int = 200) -> None:
        self._send(json.dumps(data, default=str).encode("utf-8"), "application/json; charset=utf-8", status)

    def _static(self, path: str) -> None:
        name = "index.html" if path == "/" else path.removeprefix("/static/")
        allowed = {p.name: p for p in paths.STATIC.iterdir() if p.is_file() and p.suffix in TYPES}
        if name not in allowed:  # only names that exist in the folder, so no path can escape it
            raise LookupError("no such page")
        self._send(allowed[name].read_bytes(), TYPES[allowed[name].suffix])

    def _stream(self, rid: str | None) -> None:
        """Server-Sent Events: a full snapshot whenever something changed, a comment every 10 s otherwise."""
        if rid is not None:
            paths.run_id(rid)
        self.close_connection = True
        self._headers(200, "text/event-stream; charset=utf-8")
        last, quiet = None, 0
        while True:
            data = api.live(rid)
            mark = api.change_mark(data)
            if mark != last:
                last, quiet = mark, 0
                self.wfile.write(b"data: " + json.dumps(data, default=str).encode("utf-8") + b"\n\n")
            elif quiet >= 10:
                quiet = 0
                self.wfile.write(b": alive\n\n")
            self.wfile.flush()
            quiet += 1
            time.sleep(1.0)  # the polling interval of this stream; each stream has its own thread

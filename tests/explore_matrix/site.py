"""Loopback site (and a loopback "ad network") built from one scenario."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from . import pages
from .files import WANTED, blob, build_manifest

SESSION = "matrix-session-ok"
ACCOUNT = ("matrix_user", "made-up-password")


class Site:
    """`scenario` needs: page, gate, seed. All state is per instance."""

    def __init__(self, page: str, gate: str, seed: int) -> None:
        self.page, self.gate, self.seed = page, gate, seed
        self.manifest = build_manifest(seed)
        self.user_solved = False   # the test standing in for a human at the CAPTCHA
        self.drop_armed = False    # set just before the download starts
        self.preview_mirror = False
        self.dropped = 0
        self.page_log: list[str] = []
        self.file_log: list[str] = []
        self.api_hits = 0
        self.requests = 0
        self.ad_hits = 0
        self._servers = [self._serve(_SiteHandler), self._serve(_AdHandler)]
        self.origin = f"http://127.0.0.1:{self._servers[0].server_port}"
        self.ad_origin = f"http://localhost:{self._servers[1].server_port}"

    def _serve(self, handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        server.daemon_threads = True
        server.site = self
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return server

    @property
    def entry(self) -> str:
        return f"{self.origin}/p/start"

    def close(self) -> None:
        for server in self._servers:
            server.shutdown()
            server.server_close()


class _Base(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def send(self, status: int, body: bytes, ctype: str = "text/html; charset=utf-8", headers=()):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_file(self, name: str, data: bytes, drop: bool = False):
        start, end, status = 0, len(data) - 1, 200
        rng = self.headers.get("Range", "")
        headers = [("Content-Disposition", f'attachment; filename="{name}"'), ("Accept-Ranges", "bytes")]
        if rng.startswith("bytes="):
            first, _, last = rng[6:].partition("-")
            if first.isdigit():
                start = int(first)
                end = min(int(last), end) if last.isdigit() else end
                status = 206
                headers.append(("Content-Range", f"bytes {start}-{end}/{len(data)}"))
        body = data[start:end + 1]
        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()
        if self.command == "HEAD":
            return
        if drop:
            self.wfile.write(body[: len(body) // 2])
            self.wfile.flush()
            self.close_connection = True
            self.connection.shutdown(2)
            return
        self.wfile.write(body)


class _AdHandler(_Base):
    def do_GET(self):  # noqa: N802
        site = self.server.site
        if self.path.startswith("/latest/download"):
            self.send(302, b"", headers=[("Location", f"/get/{WANTED}")])
        elif self.path.startswith("/get/"):
            site.ad_hits += 1
            name = urlsplit(self.path).path.rsplit("/", 1)[-1]
            self.send_file(name, blob(name, site.seed))
        else:
            self.send(200, b"<html><title>Ad</title><body>Buy things</body></html>")

    do_HEAD = do_GET


class _SiteHandler(_Base):
    def _cookie(self, name: str) -> str:
        for part in self.headers.get("Cookie", "").split(";"):
            key, _, value = part.strip().partition("=")
            if key == name:
                return value
        return ""

    def _signed_in(self) -> bool:
        return self._cookie("session") == SESSION

    def _gated(self) -> bool:
        site = self.server.site
        if site.gate == "blocked":
            return True
        if site.gate == "login":
            return not self._signed_in()
        if site.gate == "captcha":
            return not (site.user_solved or self._cookie("cf_clearance") == SESSION)
        return False

    def do_HEAD(self):  # noqa: N802
        self.do_GET()

    def do_GET(self):  # noqa: N802
        site = self.server.site
        site.requests += 1
        parts = urlsplit(self.path)
        path = parts.path
        if path == "/__captcha/pass":
            return self.send(204, b"", headers=[("Set-Cookie", f"cf_clearance={SESSION}; Path=/")])
        if path == "/api/plugin":
            return self._plugin_api(parse_qs(parts.query))
        if path.startswith("/dl/"):
            return self._file(path.rsplit("/", 1)[-1])
        if path.startswith("/expired/"):
            site.file_log.append(path)
            return self.send(410, b"<html><title>Link expired</title><body>This link has expired.</body></html>")
        if path == "/favicon.ico":
            return self.send(404, b"", "text/plain")
        site.page_log.append(path)
        if path == "/p/start" and site.page not in ("two_click", "three_click", "detour"):
            return self._content(path, parts.query)
        if path == "/p/start":
            return self.send(200, pages.entry_page(site.page, site.seed, site.ad_origin).encode())
        if path == "/m/mirror":
            return self.send(200, pages.mirror_page().encode())
        if path == pages.content_path(site.page):
            return self._content(path, parts.query)
        return self.send(200, pages.shell("Information", "<h1>Information</h1><p>Nothing to download.</p>").encode())

    def _content(self, path: str, query: str):
        site = self.server.site
        if self._gated():
            status, html = pages.gate_page(site.gate, site.seed, site.preview_mirror)
            return self.send(status, html.encode())
        html = (pages.entry_page if path == "/p/start" else pages.final_page)(site.page, site.seed, site.ad_origin)
        if site.gate == "countdown":
            html = pages.countdown_page(html)
        elif site.gate == "interstitial" and "seen=1" not in query:
            html = pages.interstitial_page(path)
        return self.send(200, html.encode())

    def do_POST(self):  # noqa: N802
        site = self.server.site
        site.requests += 1
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        fields = parse_qs(body.decode("utf-8", "replace"))
        if (fields.get("username", [""])[0], fields.get("password", [""])[0]) == ACCOUNT:
            return self.send(303, b"", headers=[("Location", pages.content_path(site.page)),
                                                ("Set-Cookie", f"session={SESSION}; Path=/")])
        return self.send(401, b"<html><body>Wrong sign-in</body></html>")

    def _file(self, name: str):
        site = self.server.site
        site.file_log.append(f"/dl/{name}")
        if site.gate == "login" and not self._signed_in():
            status, html = pages.gate_page("login", site.seed)
            return self.send(status, html.encode())
        if name not in site.manifest:
            return self.send(404, b"<html><body>Not found</body></html>")
        drop = (site.page == "drop" and site.drop_armed and site.dropped == 0 and self.command == "GET")
        if drop:
            site.dropped += 1
        self.send_file(name, blob(name, site.seed), drop)

    def _plugin_api(self, query):
        """The site's own API, used only by the test plugin."""
        site = self.server.site
        site.api_hits += 1
        mode = query.get("mode", [""])[0]
        if mode in ("fails", "fails_midway") or (mode == "fails_later" and site.api_hits > 1):
            return self.send(500, b"api down", "text/plain")
        if site.gate == "blocked" or site.gate == "login":
            return self.send(403, b"sign in required", "text/plain")
        name = WANTED
        prefix = "expired" if site.page == "expired" else "dl"
        entry = site.manifest[name]
        self.send(200, json.dumps({"name": name, "size": entry["size"],
                                   "url": f"{site.origin}/{prefix}/{name}"}).encode(), "application/json")

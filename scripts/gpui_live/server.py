"""The only site the checks visit: a small web server on this computer."""

import hashlib
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BODY = hashlib.shake_256(b"mossdl").digest(6 * 1024 * 1024)
CHUNK = 64 * 1024


class Files(BaseHTTPRequestHandler):
    """/slow* takes several seconds and /gone* is a 404. `files` and `pages` answer by path; any other path is BODY."""

    protocol_version = "HTTP/1.1"
    files: dict[str, bytes] = {}
    pages: dict[str, str] = {}
    redirects: dict[str, str] = {}
    # Hosts asked for through this server as a proxy. curl and the Rust helpers do that; see session.py.
    outside: set[str] = set()

    def do_HEAD(self) -> None:
        self.reply(body=False)

    def do_GET(self) -> None:
        self.reply(body=True)

    def do_CONNECT(self) -> None:
        self.outside.add(self.path)
        self.close_connection = True
        self.send_error(403, "live check: not this computer")

    def reply(self, body: bool) -> None:
        if self.path.startswith("http"):
            return self.do_CONNECT()
        path = self.path.split("?")[0]
        if "gone" in path:
            self.send_error(404)
        elif path in self.redirects:
            self.send_response(302)
            self.send_header("Location", self.redirects[path])
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path in self.pages:
            if "slow" in path:
                time.sleep(6)
            self.send(self.pages[self.path].encode(), "text/html; charset=utf-8", body)
        else:
            self.send_file(self.files.get(path, BODY), body)

    def send(self, data: bytes, kind: str, body: bool) -> None:
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if body:
            self.wfile.write(data)

    def send_file(self, data: bytes, body: bool) -> None:
        start, end = 0, len(data) - 1
        wanted = self.headers.get("Range")
        if wanted:
            first, last = wanted.removeprefix("bytes=").split("-")
            start, end = int(first), min(int(last or end), end)
        self.send_response(206 if wanted else 200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if wanted:
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
        self.end_headers()
        if not body:
            return
        try:
            for at in range(start, end + 1, CHUNK):
                self.wfile.write(data[at : min(at + CHUNK, end + 1)])
                if "slow" in self.path:
                    time.sleep(0.12)
        except OSError:
            pass  # The app closed the connection, for example on Pause.

    def log_message(self, *_: object) -> None:
        pass


def serve(handler: type[BaseHTTPRequestHandler]) -> ThreadingHTTPServer:
    ThreadingHTTPServer.handle_error = lambda *_: None  # Dropped connections are part of the test.
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server

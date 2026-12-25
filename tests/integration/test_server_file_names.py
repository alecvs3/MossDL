"""A download is saved under the server's name when the link's name was only a guess."""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from engine.service import EngineService

BODY = b"PK\x03\x04" + b"x" * 5000
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 5000
PAGE = b"<!doctype html><title>Sign in</title>" + b" " * 5000
# path -> (Content-Type, Content-Disposition[, body])
FILES = {
    "/get.php": ("application/octet-stream", "attachment; filename=\"Real Name.zip\""),
    "/v1.2.3": ("application/zip", None),
    "/photo%20one.heic": ("application/octet-stream", None),
    "/blob": ("application/octet-stream", None, PNG),
    "/program": ("application/octet-stream", None, b"MZ" + b"x" * 5000),
    "/sign-in": ("text/html", None, PAGE),
    "/hidden-page": ("application/octet-stream", None, PAGE),
}


class _Handler(BaseHTTPRequestHandler):
    def _reply(self, *, send: bool) -> None:
        kind, disposition, *rest = FILES[self.path.split("?")[0]]
        body = rest[0] if rest else BODY
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        if disposition:
            self.send_header("Content-Disposition", disposition)
        self.end_headers()
        if send:
            self.wfile.write(body)

    def do_GET(self) -> None:
        self._reply(send=True)

    def do_HEAD(self) -> None:
        self._reply(send=False)

    def log_message(self, *_args) -> None:
        return


class ServerFileNameTests(unittest.TestCase):
    def test_saved_names(self) -> None:
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as raw:
            service = EngineService(Path(raw) / "data")
            try:
                for path, given, expected in (
                    ("/get.php?id=1", None, "Real Name.zip"),
                    ("/get.php?id=2", "Mine.zip", "Mine.zip"),
                    ("/v1.2.3", None, "v1.2.3.zip"),
                    ("/photo%20one.heic", None, "photo one.heic"),
                    ("/blob", None, "blob.png"),
                    ("/blob?2", "My picture", "My picture.png"),
                    ("/program", None, "program"),
                    ("/sign-in", "Saved page.html", "Saved page.html"),
                    ("/sign-in?2", None, None),
                    ("/hidden-page", None, None),
                ):
                    with self.subTest(path=path, given=given):
                        folder = Path(raw) / f"out{abs(hash((path, given)))}"
                        params = {"url": f"http://127.0.0.1:{server.server_port}{path}", "destination": str(folder)}
                        if given:
                            params["display_name"] = given
                        task = service.dispatch("add_task", params)
                        service.dispatch("download_task", {"id": task["id"], "backend": "rust"})
                        deadline = time.monotonic() + 20
                        while time.monotonic() < deadline:
                            loaded = service.store.get(task["id"])
                            if loaded and loaded.state in {"completed", "failed", "canceled", "needs_user", "retrying"}:
                                break
                            time.sleep(0.05)
                        if expected is None:
                            self.assertNotEqual(loaded.state, "completed", "a web page passed as a file")
                            continue
                        self.assertEqual(loaded.state, "completed", loaded.error)
                        self.assertEqual([p.name for p in folder.rglob("*") if p.is_file()], [expected])
                        self.assertEqual(loaded.display_name, expected)
            finally:
                service.close()
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()

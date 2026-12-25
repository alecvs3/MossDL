"""Hosts that refuse a Range header and serve a link once, as Rapidgator's file server did on 2026-12-24."""
from __future__ import annotations

import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

from engine.models import ResolvedItem
from engine.reliability import TransportSignalError, decide_retry
from engine.rust_backend import RustTransferBackend, find_transfer_core

BODY = b"Rar!" + bytes(range(256)) * 12288  # over the size from which the core uses ranges


class _OnceServer(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _refuse(self, status: int, reason: str) -> None:
        body = f'{{"error":"{reason}","success":false}}'.encode()
        self.send_response(status)
        self.send_header("X-Error", reason)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        asked = self.headers.get("Range")
        self.server.seen.append(asked)
        if asked:
            return self._refuse(400, "Unexpected range request")
        if self.server.used:
            return self._refuse(404, "Download session unexpected state - 10")
        self.server.used = True
        self.send_response(200)
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        self.wfile.write(BODY[:len(BODY) // 2 if self.path == "/cut" else None])
        self.close_connection = True

    def log_message(self, *_args):
        pass


@unittest.skipIf(find_transfer_core() is None, "transfer-core binary is not built")
class WholeFileTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _OnceServer)
        self.server.daemon_threads, self.server.seen, self.server.used = True, [], False
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def download(self, path: str = "/file", size: int | None = None, whole: bool = True) -> ResolvedItem:
        url = f"http://127.0.0.1:{self.server.server_port}{path}"
        item = ResolvedItem("generic", url, "a.rar", "a.rar", size=size, direct_url=url,
                            metadata={"max_segments": 1, **({"whole_file_only": True} if whole else {})})
        self.assertEqual(RustTransferBackend().download(item, self.root).read_bytes(), BODY)
        return item

    def test_one_request_without_a_range_gets_the_file(self):
        for size in (None, len(BODY) - 5000, len(BODY) + 5000):  # a page's rounded size must not matter
            with self.subTest(size=size):
                self.server.used, self.server.seen[:] = False, []
                (self.root / "a.rar").unlink(missing_ok=True)
                self.assertEqual(self.download(size=size).size, len(BODY))
                self.assertEqual(self.server.seen, [None])

    def test_an_old_partial_is_started_over(self):
        (self.root / "a.rar.part").write_bytes(b"old")
        (self.root / "a.rar.part.ranges.json").write_text("{}")
        self.download()
        self.assertEqual(self.server.seen, [None])
        self.assertEqual([path.name for path in self.root.iterdir()], ["a.rar"])

    def test_a_cut_transfer_does_not_ask_the_used_link_again(self):
        with self.assertRaises(RuntimeError) as caught:
            self.download("/cut")
        self.assertIn("Retry to start over", str(caught.exception))
        self.assertFalse(decide_retry(caught.exception, 0).retry)  # a new link costs a wait and a CAPTCHA
        self.assertEqual(self.server.seen, [None])

    def test_without_the_setting_the_refusal_is_readable(self):
        with self.assertRaises(TransportSignalError) as caught:
            self.download(whole=False)
        self.assertEqual(caught.exception.status_code, 400)
        self.assertIn("pick another mirror", str(caught.exception))
        self.assertEqual(self.server.seen, ["bytes=0-"])


if __name__ == "__main__":
    unittest.main()

"""transfer-core against a local server: shared connections and range support that comes and goes."""
from __future__ import annotations

import hashlib
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from engine.models import ResolvedItem
from engine.rust_backend import RustTransferBackend
from engine.rust_session import find_transfer_core

MIB = 1024 * 1024
BLOCK = bytes(range(251)) * 4177  # not aligned to any power of two


def content(start: int, length: int) -> bytes:
    offset = start % len(BLOCK)
    return (BLOCK * ((offset + length) // len(BLOCK) + 1))[offset:offset + length]


@unittest.skipUnless(find_transfer_core(), "transfer-core binary not built")
class SharedHostConnectionTests(unittest.TestCase):
    def serve(self, size: int, delay: float):
        test = self
        test.live = test.peak = test.sent = 0
        test.ignore_ranges = lambda: False
        lock = threading.Lock()

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                pass

            def do_GET(self):
                first, last, ranged = 0, size - 1, self.headers.get("Range")
                if ranged and not test.ignore_ranges():
                    a, b = ranged.split("=")[1].split("-")
                    first, last = int(a), min(int(b), size - 1) if b else size - 1
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {first}-{last}/{size}")
                else:
                    self.send_response(200)
                self.send_header("Content-Length", str(last - first + 1))
                self.send_header("ETag", '"v1"')
                self.end_headers()
                with lock:
                    test.live += 1
                    test.peak = max(test.peak, test.live)
                try:
                    while first <= last:
                        chunk = content(first, min(65536, last - first + 1))
                        self.wfile.write(chunk)
                        first += len(chunk)
                        with lock:
                            test.sent += len(chunk)
                        time.sleep(delay)
                except OSError:
                    self.close_connection = True
                finally:
                    with lock:
                        test.live -= 1

        class Server(ThreadingHTTPServer):
            daemon_threads = True
            request_queue_size = 256

        server = Server(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def download(self, url: str, folder: str, name: str, size: int) -> Path:
        return RustTransferBackend(max_segments=8).download(
            ResolvedItem("generic", url, name, direct_url=f"{url}/{name}", size=size), folder)

    def test_parts_share_the_hosts_connections(self) -> None:
        size = 40 * MIB
        url = self.serve(size, 0.02)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            paths: list[Path] = []
            threads = [threading.Thread(target=lambda n=n: paths.append(self.download(url, folder, f"p{n}.bin", size)))
                       for n in range(8)]
            [t.start() for t in threads]
            [t.join(60) for t in threads]
            self.assertEqual(len(paths), 8)
            expected = hashlib.sha256(content(0, size)).hexdigest()
            for path in paths:
                self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), expected)
        # Every part's first connection is always allowed, so allow a few over 32.
        self.assertLessEqual(self.peak, 40)
        self.assertGreaterEqual(self.peak, 24)

    def test_a_partial_file_survives_a_server_that_briefly_ignores_ranges(self) -> None:
        size = 96 * MIB
        url = self.serve(size, 0.005)
        ignored = []

        def ignore() -> bool:
            # Late in the transfer, three requests in a row.
            if self.sent > 60 * MIB and len(ignored) < 3:
                ignored.append(self.sent)
                return True
            return False

        self.ignore_ranges = ignore
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            path = self.download(url, folder, "big.bin", size)
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), hashlib.sha256(content(0, size)).hexdigest())
        self.assertTrue(ignored, "the server never ignored a range")
        self.assertLess(self.sent, 1.5 * size, "saved bytes were downloaded again")


if __name__ == "__main__":
    unittest.main()

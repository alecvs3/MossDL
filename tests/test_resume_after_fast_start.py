"""A download that skipped the probe keeps its progress when it is resumed."""
from __future__ import annotations

import json
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.test_rust_skip_probe import _find_core_binary  # noqa: E402

SIZE = 16 * 1024 * 1024
BLOCK = 32 * 1024


def _body(seed: int) -> bytes:
    return bytes((i * 31 + seed) & 0xFF for i in range(4096)) * (SIZE // 4096)


class _Origin:
    """Serves ranges slowly; `tag_for(request_number)` picks the version headers."""

    def __init__(self, tag_for) -> None:
        self.sent = 0
        self.delay = 0.004
        self.count = 0
        self.body = _body(7)
        lock = threading.Lock()
        origin = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args) -> None:
                return

            def do_GET(self) -> None:
                with lock:
                    origin.count += 1
                    headers = tag_for(origin.count)
                body = origin.body
                match = re.match(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
                wanted = self.headers.get("If-Range")
                ranged = match and (wanted is None or wanted == headers.get("ETag"))
                start = int(match[1]) if ranged else 0
                end = min(int(match[2] or SIZE - 1), SIZE - 1) if ranged else SIZE - 1
                self.send_response(206 if ranged else 200)
                self.send_header("Content-Length", str(end - start + 1))
                self.send_header("Accept-Ranges", "bytes")
                if ranged:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{SIZE}")
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                try:
                    for at in range(start, end + 1, BLOCK):
                        chunk = body[at:min(at + BLOCK, end + 1)]
                        self.wfile.write(chunk)
                        with lock:
                            origin.sent += len(chunk)
                        time.sleep(origin.delay)
                except OSError:
                    self.close_connection = True

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.server.handle_error = lambda *args: None
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/file.bin"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class _Core:
    def __init__(self, log: Path) -> None:
        self.log = log.open("ab")
        self.proc = subprocess.Popen([str(_find_core_binary())], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=self.log, text=True, encoding="utf-8")
        self.messages: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.proc.stdout:
            if line.strip():
                self.messages.put(json.loads(line))

    def send(self, request_id: int, method: str, params: dict) -> None:
        self.proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}) + "\n")
        self.proc.stdin.flush()

    def reply(self, request_id: int, timeout: float = 30) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            message = self.messages.get(timeout=max(0.01, deadline - time.monotonic()))
            if message.get("id") == request_id:
                return message

    def close(self) -> None:
        self.proc.kill()
        self.proc.wait(10)
        self.proc.stdin.close()
        self.proc.stdout.close()
        self.log.close()


class ResumeAfterFastStart(unittest.TestCase):
    def _params(self, origin: _Origin, folder: str, connections: int = 4) -> dict:
        return {"url": origin.url, "root": folder, "relative_path": "file.bin", "headers": {}, "size": SIZE,
                "known_size": SIZE, "known_accept_ranges": True, "max_segments": connections, "min_segment_size": 1024 * 1024 if connections > 1 else SIZE,
                "transfer_id": "resume-test"}

    def _pause_and_resume(self, tag_for, connections=(4, 4), before_resume=None):
        origin = _Origin(tag_for)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            log = Path(folder) / "core.log"
            core = _Core(log)
            try:
                core.send(1, "download", self._params(origin, folder, connections[0]))
                deadline = time.monotonic() + 20
                while origin.sent < SIZE // 2 and time.monotonic() < deadline:
                    time.sleep(0.01)
                core.send(2, "pause", {"transfer_id": "resume-test"})
                self.assertIn("error", core.reply(1))
                time.sleep(0.3)
                origin.sent, origin.delay = 0, 0
                if before_resume:
                    before_resume(origin)
                core.send(3, "download", self._params(origin, folder, connections[1]))
                self.assertIn("result", core.reply(3))
                self.assertTrue((Path(folder) / "file.bin").read_bytes() == origin.body, "wrong bytes")
                self.assertEqual(sorted(p.name for p in Path(folder).iterdir()), ["core.log", "file.bin"])
                return origin.sent, log.read_text(encoding="utf-8", errors="replace")
            finally:
                core.close()
                origin.close()

    def test_progress_is_kept_for_every_kind_of_version_tag(self) -> None:
        date = "Mon, 01 Dec 2025 10:00:00 GMT"
        tags = {"etag": {"ETag": '"v1"'}, "date": {"Last-Modified": date}, "weak": {"ETag": 'W/"v1"'}, "none": {}}
        cases = [(name, (4, 4)) for name in tags] + [(name, (1, 1)) for name in tags] + [("etag", (4, 1)), ("etag", (1, 4))]
        for name, connections in cases:
            with self.subTest(tag=name, connections=connections):
                sent, log = self._pause_and_resume(lambda _n: tags[name], connections)
                self.assertLess(sent, SIZE * 0.8, log[-2000:])
                self.assertNotIn("RESUME_INVALIDATED", log)

    def test_a_file_that_changed_while_paused_is_fetched_again(self) -> None:
        for connections in (4, 4), (1, 1), (4, 1), (1, 4):
            for header, old, new in ("ETag", '"v1"', '"v2"'), ("Last-Modified", "Mon, 01 Dec 2025 10:00:00 GMT", "Tue, 02 Dec 2025 10:00:00 GMT"):
                with self.subTest(connections=connections, header=header):
                    state = {header: old}

                    def replace_file(origin):
                        origin.body = _body(99)
                        state[header] = new

                    sent, _log = self._pause_and_resume(lambda _n: state, connections, replace_file)
                    self.assertGreaterEqual(sent, SIZE)

    def test_a_version_change_during_the_download_starts_over(self) -> None:
        origin = _Origin(lambda n: {"ETag": '"old"' if n == 1 else '"new"'})
        origin.delay = 0.001
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            core = _Core(Path(folder) / "core.log")
            try:
                core.send(1, "download", self._params(origin, folder))
                self.assertIn("result", core.reply(1))
                self.assertTrue((Path(folder) / "file.bin").read_bytes() == origin.body, "wrong bytes")
                self.assertIn("[SKIP_PROBE_FALLBACK]", (Path(folder) / "core.log").read_text(encoding="utf-8"))
            finally:
                core.close()
                origin.close()


if __name__ == "__main__":
    unittest.main()

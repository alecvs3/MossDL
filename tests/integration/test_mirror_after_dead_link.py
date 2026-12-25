"""A dead link moves on to the next mirror; a refusal by the site does not."""
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

from engine.rust_session import find_transfer_core

DATA = bytes(range(256)) * 512


class Handler(BaseHTTPRequestHandler):
    seen: list[str] = []

    def answer(self, body: bool) -> None:
        Handler.seen.append(self.path)
        status = {"/dead": 404, "/refused": 403}.get("/" + self.path.split("/")[1], 200)
        data = DATA if status == 200 else b"no"
        self.send_response(status)
        self.send_header("Content-Type", "application/octet-stream" if status == 200 else "text/plain")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if body:
            self.wfile.write(data)

    def do_GET(self) -> None:
        self.answer(True)

    def do_HEAD(self) -> None:
        self.answer(False)

    def log_message(self, *_args) -> None:
        return


@unittest.skipUnless(find_transfer_core(), "transfer-core is not built")
class MirrorAfterDeadLinkTests(unittest.TestCase):
    def setUp(self) -> None:
        from engine.service import EngineService
        Handler.seen = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        self.folder = TemporaryDirectory(ignore_cleanup_errors=True)
        self.service = EngineService(self.folder.name)

    def tearDown(self) -> None:
        self.service.close()
        self.server.shutdown()
        self.server.server_close()
        self.folder.cleanup()

    def download(self, first: str, *mirrors: str, wait: float = 40):
        out = Path(self.folder.name) / "out"
        task = self.service.dispatch("add_task", {"url": self.base + first, "destination": str(out),
                                                  "alternate_urls": [{"url": self.base + m} for m in mirrors]})
        self.service.dispatch("download_task", {"id": task["id"]})
        end = time.monotonic() + wait
        while time.monotonic() < end:
            now = self.service.store.get(task["id"])
            if now.state in {"completed", "failed", "needs_user"}:
                break
            time.sleep(0.1)
        return now, out

    def test_moves_past_dead_links_to_a_working_mirror(self) -> None:
        task, out = self.download("/dead/tool.bin", "/dead/two/tool.bin", "/good/tool.bin")
        self.assertEqual(task.state, "completed", task.error)
        self.assertEqual((out / "tool.bin").read_bytes(), DATA)

    def test_gives_up_when_every_mirror_is_dead(self) -> None:
        task, _ = self.download("/dead/tool.bin", "/dead/two/tool.bin")
        self.assertEqual(task.state, "failed")

    def test_a_refusal_is_not_worked_around(self) -> None:
        task, _ = self.download("/refused/tool.bin", "/good/tool.bin", wait=12)
        self.assertNotEqual(task.state, "completed")
        self.assertFalse(any(p.startswith("/good") for p in Handler.seen))


if __name__ == "__main__":
    unittest.main()

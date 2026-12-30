"""A download Rust hands over is often the first thing this engine sees, with routes only Rust has saved."""
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from engine.db import TaskStore
from tests.fixtures.seam_harness import EngineSeamHarness

BODY = b"x" * 200_000


class Site(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        self.wfile.write(BODY)

    def log_message(self, *_):
        pass


class HandedOverRouteTests(unittest.TestCase):
    def handed_over(self, route: str) -> dict:
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=site.serve_forever, daemon=True).start()
        self.addCleanup(site.server_close)
        self.addCleanup(site.shutdown)
        url = f"http://127.0.0.1:{site.server_port}/a.bin"
        store = TaskStore(folder / "downloads.sqlite3")
        store.save_route_profile({"id": "settings-proxy", "kind": "http_proxy", "endpoint": url.removesuffix("/a.bin"), "enabled": True})
        item = json.dumps([{"provider": "generic", "source_url": url, "display_name": "a.bin", "relative_path": "a.bin", "size": len(BODY)}])
        store.db.execute(
            "INSERT INTO tasks (id, source_url, destination, display_name, provider, state, size, resolved_json, backend, queue_id, route_profile_id, created_at, updated_at) "
            "VALUES ('one', ?, ?, 'a.bin', 'generic', 'queued', ?, ?, 'rust', 'default', ?, 1, 1)", (url, str(folder / "files"), len(BODY), item, route))
        store.db.commit()
        store.db.close()
        with patch.dict(os.environ, {"MOSSDL_SCHEDULER_OWNER": "rust"}), EngineSeamHarness(folder) as harness:
            harness.service.dispatch("download_task", {"id": "one", "_rust_handed_off": True})
            end = time.monotonic() + 20
            while (task := harness.service.store.get("one")).state not in {"completed", "failed"} and time.monotonic() < end:
                time.sleep(0.05)
            return task.to_dict()

    def test_the_normal_connection_is_there_although_rust_saved_a_route_first(self):
        self.assertEqual(self.handed_over("direct")["state"], "completed")

    def test_a_route_that_is_gone_is_told_and_not_tried_for_ever(self):
        task = self.handed_over("gone")
        self.assertEqual(task["state"], "failed")
        self.assertIn("no longer configured", task["error"])


if __name__ == "__main__":
    unittest.main()

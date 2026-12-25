"""Phase 2 & 3 tests: tiered parallel safe HTTP route probing + lazy mirror failover."""
from __future__ import annotations

import contextlib
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from engine.element_scorer import MatrixElement
from engine.explore_route_probe import probe_top_routes
from engine.models import DownloadTask
from engine.other_hosts import choices as other_host_choices, failover_package_siblings
from engine.service import EngineService


class ExploreRouteProbeTests(unittest.TestCase):
    def setUp(self) -> None:
        self._stack = contextlib.ExitStack()
        self.addCleanup(self._stack.close)
        self.paths_hit: list[str] = []
        paths_hit = self.paths_hit

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                paths_hit.append(self.path)
                if self.path == "/dead":
                    self.send_response(404)
                    self.end_headers()
                    return
                if self.path == "/soft404":
                    body = b"<html><body>Error: File has been deleted by owner</body></html>"
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path == "/real-file":
                    body = b"PK\x03\x04" + b"A" * 1020
                    self.send_response(206)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Disposition", 'attachment; filename="GamePatch.zip"')
                    self.send_header("Content-Range", "bytes 0-1023/1048576")
                    self.send_header("Accept-Ranges", "bytes")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path == "/logout":
                    self.send_response(200)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<html><body>Normal page</body></html>")

            def log_message(self, *_args) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self._stack.callback(self.server.server_close)
        self._stack.callback(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def _el(self, eid: str, url: str, score: int, *, tag: str = "a", method: str = "GET") -> MatrixElement:
        return MatrixElement(
            id=eid, tag=tag, text=eid, target_url=url, host="127.0.0.1",
            score=score, category="high_utility", method=method,
        )

    def test_parallel_probe_prunes_dead_promotes_direct_and_skips_unsafe_and_quota_hosts(self) -> None:
        dead = self._el("dead", f"{self.base}/dead", 90)
        soft = self._el("soft", f"{self.base}/soft404", 88)
        real = self._el("real", f"{self.base}/real-file", 75)
        unsafe = self._el("logout", f"{self.base}/logout", 95)
        quota_host = self._el("dd", "https://ddownload.com/abc123456789/part1.rar", 94)
        btn = self._el("btn", f"{self.base}/page", 93, tag="button")

        elements = [unsafe, quota_host, btn, dead, soft, real]
        results = probe_top_routes(elements, f"{self.base}/origin", enabled=True, max_probes=4)

        self.assertEqual(len(results), 3)
        self.assertNotIn("/logout", self.paths_hit)
        self.assertFalse(dead.followable)
        self.assertLessEqual(dead.score, 5)
        self.assertFalse(soft.followable)
        self.assertLessEqual(soft.score, 5)
        self.assertEqual(real.filename_hint, "GamePatch.zip")
        self.assertEqual(real.size_hint, "1.0 MB")
        self.assertGreaterEqual(real.score, 92)
        self.assertEqual(real.category, "high_utility")


class LazyMultiMirrorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._stack = contextlib.ExitStack()
        self.addCleanup(self._stack.close)
        self.root = self._stack.enter_context(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        self.svc = EngineService(self.root)
        self._stack.callback(self.svc.close)

    def test_other_hosts_accepts_redirect_wrapped_mirror_and_ranks_quota_free_first(self) -> None:
        task = DownloadTask(
            "https://ddownload.com/abcde1234567/Game.rar",
            self.root,
            state="needs_user",
            user_action="browser_handoff",
            alternate_urls=[
                {"url": "https://rapidgator.net/file/111/Game.rar.html", "host": "rapidgator.net"},
                {"url": "https://gamebounty.st/api/dl/game/abc", "host": "pixeldrain.com", "found_on": "https://gamebounty.st/game"},
            ],
        )
        self.svc.store.save(task)
        offered = other_host_choices(self.svc, task)
        self.assertIn("pixeldrain.com", offered)
        self.assertIn("rapidgator.net", offered)
        # Pixeldrain (quota-free) must rank ahead of Rapidgator (limited quota)
        self.assertEqual(list(offered.keys())[0], "pixeldrain.com")

    def test_failover_package_siblings_switches_unstarted_parts_to_healthy_mirror(self) -> None:
        pkey = "megaup.net:game-pack"
        p1 = DownloadTask(
            "https://megaup.net/aaa/Game.part1.rar", self.root, state="failed",
            package_key=pkey, package_part_number=1, package_part_count=3,
        )
        p2 = DownloadTask(
            "https://megaup.net/bbb/Game.part2.rar", self.root, state="pending_probe",
            package_key=pkey, package_part_number=2, package_part_count=3,
            alternate_urls=[{"url": "https://pixeldrain.com/u/part2id", "host": "pixeldrain.com", "found_on": "https://site.example/game"}],
        )
        self.svc.store.save(p1)
        self.svc.store.save(p2)

        switched = failover_package_siblings(self.svc, pkey, "megaup.net", "leaders_exhausted")
        self.assertEqual(switched, [p2.id])
        updated = self.svc.store.get(p2.id)
        self.assertEqual(updated.source_url, "https://pixeldrain.com/u/part2id")
        self.assertEqual(updated.referrer, "https://site.example/game")
        self.assertEqual(updated.state, "queued")


if __name__ == "__main__":
    unittest.main()

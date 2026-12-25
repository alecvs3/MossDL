"""A host that asks for a check or a sign-in: the other hosts are offered, never taken without asking."""
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from engine import other_hosts
from engine.concurrency_auditor import CooldownStatus
from engine.errors import NeedsUser
from engine.fallback import source_fingerprint
from engine.models import DownloadTask
from engine.rust_session import find_transfer_core
from engine.service import EngineService
from tests.chaos.helpers import set_direct_resolver, wait_until

HERE = "https://buzzheavier.com/f/made-up-1"
PIXELDRAIN, GOFILE = "https://pixeldrain.com/u/madeup01", "https://gofile.io/d/madeup02"
DATA = bytes(range(256)) * 512


class OtherHostsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.service = EngineService(str(self.folder / "data"))
        self.addCleanup(self.service.close)
        self.service._engine_paused = True  # the work loop must not take up the stopped tasks made here

    def stopped(self, *mirrors: str, url: str = HERE, action: str | None = "captcha", **fields) -> DownloadTask:
        task = DownloadTask(url, str(self.folder / "out"), display_name="tool.bin", **fields)
        task.alternate_urls = [{"url": mirror} for mirror in mirrors]
        self.service.store.save(task)
        task.user_action, task.user_challenge = action, {"id": "c1", "solver_active": False}
        self.service._transition(task, "needs_user", "TaskNeedsUser", "Verify")
        return self.service.store.get(task.id)

    def offered(self, task) -> list[str]:
        return (task.user_challenge or {}).get("other_hosts", [])

    def test_offers_hosts_least_trouble_first(self):
        task = self.stopped(GOFILE, PIXELDRAIN)
        self.assertEqual(self.offered(task), sorted(["gofile.io", "pixeldrain.com"], key=other_hosts.effort))
        with mock.patch.object(other_hosts, "effort", side_effect=lambda host: host != "pixeldrain.com"):
            self.assertEqual(self.offered(self.stopped(GOFILE, PIXELDRAIN)), ["pixeldrain.com", "gofile.io"])

    def test_nothing_is_offered_without_another_valid_host(self):
        self.assertNotIn("other_hosts", self.stopped().user_challenge)
        # The same host again, a page no plugin downloads from, and something that is no web address.
        self.assertEqual(self.offered(self.stopped("https://www.buzzheavier.com/f/made-up-2", "https://blog.example/post", "magnet:?xt=1")), [])
        self.assertEqual(self.offered(self.stopped(PIXELDRAIN, selected_item_ids=["one"])), [])
        self.assertEqual(self.offered(self.stopped(PIXELDRAIN, action="disk_space")), [])

    def test_a_host_that_failed_or_cools_down_is_left_out(self):
        for outcome in ("failed", "unavailable", "quota_exceeded", "blocked"):
            task = self.stopped(PIXELDRAIN, GOFILE)
            self.service.store.record_provider_attempt(task.id, source_fingerprint(PIXELDRAIN), "pixeldrain", "direct", outcome)
            self.assertEqual(list(other_hosts.choices(self.service, task)), ["gofile.io"], outcome)
        cooling = lambda host: CooldownStatus(host == "gofile.io", 60.0, "busy")
        with mock.patch.object(other_hosts.host_control, "cooldown", side_effect=cooling):
            self.assertEqual(self.offered(self.stopped(PIXELDRAIN, GOFILE)), ["pixeldrain.com"])

    def test_a_refused_download_offers_and_a_broken_one_does_not(self):
        for error, expected in (("401 unauthorized", ["pixeldrain.com"]), ("403 forbidden", ["pixeldrain.com"]), ("checksum mismatch", [])):
            task = DownloadTask(HERE, str(self.folder / "out"), alternate_urls=[{"url": PIXELDRAIN}])
            self.service.store.save(task)
            self.service._transition(task, "failed", "TaskFailed", error)
            self.assertEqual(self.offered(self.service.store.get(task.id)), expected, error)

    def test_switching_starts_clean_on_the_same_task(self):
        out = self.folder / "out"
        out.mkdir()
        task = self.stopped(PIXELDRAIN, completed_bytes=5, size=10, account_ref="old", request_headers={"Cookie": "a=b"})
        (out / "tool.bin.part").write_bytes(b"bytes")
        (out / "tool.bin.part.ranges.json").write_text("{}")
        real, calls = self.service.dispatch, []
        self.service.dispatch = lambda method, params=None: calls.append(method) or {} if method == "retry_task" else real(method, params)
        self.service.dispatch("switch_task_host", {"id": task.id, "host": "pixeldrain.com"})
        now = self.service.store.get(task.id)
        self.assertEqual((now.source_url, now.state, now.completed_bytes, now.size), (PIXELDRAIN, "queued", 0, None))
        self.assertEqual((now.account_ref, now.request_headers, now.user_action), (None, {}, None))
        self.assertEqual(list(out.iterdir()), [], "no byte of the old host is kept")
        self.assertEqual(calls, ["retry_task"])

    def test_refuses_while_the_app_solves_and_for_hosts_not_offered(self):
        task = self.stopped(PIXELDRAIN)
        with self.assertRaises(ValueError):
            self.service.dispatch("switch_task_host", {"id": task.id, "host": "gofile.io"})
        task.user_challenge = {**task.user_challenge, "solver_active": True}
        self.service.store.save(task)
        with self.assertRaises(ValueError):
            self.service.dispatch("switch_task_host", {"id": task.id, "host": "pixeldrain.com"})
        self.assertEqual(self.service.store.get(task.id).source_url, HERE)

    def test_hosts_refusing_names_checks_and_pauses(self):
        self.stopped()
        cooling = lambda host: CooldownStatus(host == "gofile.io", 60.0, "busy")
        with mock.patch.object(other_hosts.host_control, "cooldown", side_effect=cooling):
            found = self.service.dispatch("hosts_refusing", {"hosts": ["buzzheavier.com", "gofile.io", "pixeldrain.com"]})
        self.assertEqual(found["buzzheavier.com"], {"why": "captcha", "until": None})
        self.assertEqual(found["gofile.io"]["why"], "cooldown")
        self.assertAlmostEqual(found["gofile.io"]["until"], time.time() + 60, delta=10)
        self.assertNotIn("pixeldrain.com", found)

    @unittest.skipUnless(find_transfer_core(), "transfer-core is not built")
    def test_the_whole_way_stop_choose_and_finish(self):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(DATA)))
                self.end_headers()
                if self.command == "GET":
                    self.wfile.write(DATA)

            do_HEAD = do_GET

            def log_message(self, *_args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        mirror = f"http://127.0.0.1:{server.server_port}/tool.bin"
        self.service._engine_paused = False
        real = self.service.plugins.resolve_chain

        def resolve(url, *args, **kwargs):
            if url == HERE:
                raise NeedsUser("Sign in first", "login", {"url": HERE})
            return real(url, *args, **kwargs)

        set_direct_resolver(self.service, resolve)
        out = self.folder / "out"
        task = self.service.dispatch("add_task", {"url": HERE, "destination": str(out), "display_name": "tool.bin", "alternate_urls": [{"url": mirror}]})
        self.service.dispatch("download_task", {"id": task["id"]})
        get = lambda: self.service.store.get(task["id"])
        wait_until(lambda: get().state == "needs_user", msg="the host never stopped the download")
        time.sleep(1)
        self.assertEqual((get().state, get().source_url, self.offered(get())), ("needs_user", HERE, ["127.0.0.1"]), "it asks, it does not switch")
        self.service.dispatch("switch_task_host", {"id": task["id"], "host": "127.0.0.1"})
        wait_until(lambda: get().state in {"completed", "failed", "needs_user"}, timeout=30)
        self.assertEqual(get().state, "completed", get().error)
        self.assertEqual((out / "tool.bin").read_bytes(), DATA)
        self.assertEqual(self.offered(get()), [])


if __name__ == "__main__":
    unittest.main()

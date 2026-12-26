"""One download per file, whichever way it is added."""
import sqlite3
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from engine import duplicates
from engine.rust_session import find_transfer_core
from engine.service import EngineService
from tests.chaos.helpers import wait_until

LINK = "https://files.example/get/tool.zip"


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.out = self.folder / "out"
        self.out.mkdir()
        self.service = self.start()
        self.addCleanup(lambda: self.service.close())

    def start(self) -> EngineService:
        service = EngineService(str(self.folder / "data"))
        service._engine_paused = True  # nothing here may go out to the made-up links
        return service

    def add(self, url=LINK, **params):
        return self.service.dispatch("add_task", {"url": url, "destination": str(self.out), **params})

    def put(self, task_id, state, **fields):
        task = self.service.store.get(task_id)
        task.state = state
        for name, value in fields.items():
            setattr(task, name, value)
        self.service.store.save(task)

    def count(self):
        return len(self.service.store.list())

    def no_downloads(self):
        real = self.service.dispatch
        started = []

        def dispatch(method, params=None):
            if method == "download_task":
                started.append(params["id"])
                return self.service.store.get(params["id"]).to_dict()
            return real(method, params)

        self.service.dispatch = dispatch
        return started


class AddingTests(Case):
    def test_an_unfinished_download_is_named_and_not_added(self):
        first = self.add()
        self.assertNotIn("duplicate", first)
        for state in ("queued", "paused", "needs_user", "downloading", "retrying"):
            self.put(first["id"], state)
            again = self.add("http://www.files.example/get/tool.zip?utm_source=x")
            self.assertEqual((again["id"], again["state"]), (first["id"], state))
            self.assertEqual(again["duplicate"], {"status": "waiting", "existing_task_id": first["id"], "path": None})
        self.assertEqual(self.count(), 1)

    def test_a_failed_or_canceled_download_is_tried_again_with_the_new_link(self):
        started = self.no_downloads()
        old = "https://bucket.example/tool.zip?X-Amz-Date=1&X-Amz-Signature=old"
        fresh = "https://bucket.example/tool.zip?X-Amz-Date=2&X-Amz-Signature=new"
        for state in ("failed", "canceled"):
            first = self.add(old, add_anyway=True)
            self.put(first["id"], state, error="gone")
            again = self.add(fresh, alternate_urls=[{"url": "https://other.example/tool.zip"}])
            self.assertEqual((again["id"], again["state"], again["duplicate"]["status"]), (first["id"], "queued", "retried"))
            task = self.service.store.get(first["id"])
            self.assertEqual((task.source_url, task.alternate_urls), (fresh, [{"url": "https://other.example/tool.zip"}]))
            self.service.dispatch("delete_task", {"id": first["id"]})
        self.assertEqual(len(started), 2)

    def test_a_finished_download_answers_with_its_file_until_the_file_is_gone(self):
        first = self.add(display_name="tool.zip")
        (self.out / "tool.zip").write_bytes(b"done")
        self.put(first["id"], "completed", completed_bytes=4, size=4)
        again = self.add()
        self.assertEqual((again["id"], again["duplicate"]["status"]), (first["id"], "finished"))
        # Windows can spell one folder two ways (RUNNER~1, runneradmin).
        self.assertTrue(Path(again["duplicate"]["path"]).samefile(self.out / "tool.zip"), again["duplicate"])
        (self.out / "tool.zip").unlink()
        new = self.add()
        self.assertNotIn("duplicate", new)
        self.assertNotEqual(new["id"], first["id"])

    def test_add_anyway_makes_a_second_one_that_gets_its_own_name(self):
        first = self.add()
        second = self.add(add_anyway=True)
        self.assertNotEqual(first["id"], second["id"])
        self.assertEqual((second["duplicate_strategy"], first["duplicate_strategy"]), ("rename", "skip"))
        self.assertEqual(self.service.dispatch("duplicate_tasks")["ids"], [], "a copy the user asked for is not cleaned up")

    def test_different_downloads_from_one_address_are_all_added(self):
        page = "https://files.example/folder/1"
        for params in ({"selected_item_ids": ["a"]}, {"selected_item_ids": ["b"]}, {"selected_item_ids": ["a", "b"]}, {},
                       {"media_options": {"mediaMode": "audio_only"}}, {"media_options": {"mediaMode": "video_audio"}}):
            self.assertNotIn("duplicate", self.add(page, **params), params)
        self.assertIn("duplicate", self.add(page, selected_item_ids=["b", "a"]))
        self.assertIn("duplicate", self.add(page, media_options={"mediaMode": "audio_only"}))
        parts = "https://files.example/get?set=1"
        for number in (1, 2):
            self.assertNotIn("duplicate", self.add(parts, package_key="files.example:set", package_part_number=number), number)
        for label in ("Windows", "Linux"):
            self.assertNotIn("duplicate", self.add("https://files.example/app", display_name=label, name_source="link"), label)

    def test_simultaneous_requests_add_one(self):
        gate, results = threading.Barrier(8), []

        def run():
            gate.wait()
            results.append(self.add()["id"])

        threads = [threading.Thread(target=run) for _ in range(8)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual((len(results), len(set(results)), self.count()), (8, 1, 1))

    def test_two_processes_on_one_database_add_one(self):
        """The Rust side inserts without Python's lock: the check has to hold in the database."""
        other = sqlite3.connect(self.service.store.path, timeout=5)
        self.addCleanup(other.close)
        real, looked = duplicates._look, []

        def look(*args):
            answer = real(*args)
            looked.append(1)
            if len(looked) == 2:  # the last look before the insert
                other.execute("INSERT INTO tasks (id,source_url,destination,state,created_at,updated_at) VALUES ('native',?,?,'paused',1,1)",
                              (LINK, str(self.out)))
                other.commit()
            return answer

        duplicates._look = look
        self.addCleanup(setattr, duplicates, "_look", real)
        self.assertEqual(self.add()["duplicate"]["existing_task_id"], "native")
        self.assertEqual(self.count(), 1)

    def test_an_idempotency_key_adds_once(self):
        first = self.add(add_anyway=True, idempotency_key="click-1")
        self.assertEqual(self.add(add_anyway=True, idempotency_key="click-1")["id"], first["id"])
        self.assertNotEqual(self.add(add_anyway=True, idempotency_key="click-2")["id"], first["id"])
        with self.assertRaises(ValueError):
            self.add("https://files.example/other.zip", idempotency_key="click-1")

    def test_downloads_of_an_older_database_are_recognised(self):
        first = self.add()
        self.service.store.db.execute("DROP TABLE download_keys")
        self.service.store.db.commit()
        self.service.close()
        self.service = self.start()
        self.assertEqual(self.add("http://files.example/get/tool.zip")["duplicate"]["existing_task_id"], first["id"])

    def test_a_download_that_moved_to_another_host_keeps_its_first_link(self):
        first = self.add()
        self.put(first["id"], "paused", source_url="https://other.example/x/tool.zip")
        self.assertEqual(self.add()["duplicate"]["existing_task_id"], first["id"])
        self.assertEqual(self.add("https://other.example/x/tool.zip")["duplicate"]["existing_task_id"], first["id"])

    def test_links_from_the_list_are_checked_too(self):
        first = self.add()
        self.service.dispatch("linkgrabber_add", {"text": LINK + " https://files.example/new.zip"})
        made = self.service.dispatch("linkgrabber_enqueue", {"destination": str(self.out)})
        self.assertEqual(sorted("duplicate" in task for task in made), [False, True])
        self.assertIn(first["id"], [task["id"] for task in made])
        self.assertEqual(self.count(), 2)


    def test_captured_links_are_told_apart_by_the_part_that_is_not_kept(self):
        self.service.dispatch("session_register", {"reference": "session-1", "provider_id": "generic"})

        def capture(batch, token, **params):
            self.service.dispatch("browser_capture_batch", {
                "version": "browser-capture/1", "type": "candidate_batch", "batch_id": batch, "request_id": batch,
                "origin": {"extension_origin": "chrome-extension://fixture", "page_origin": "https://files.example"},
                "page": {"url": "https://files.example/page"}, "session_ref": "session-1",
                "candidates": [{"url": f"https://files.example/get.php?token={token}", "filename": "tool.zip"}]})
            return self.service.dispatch("capture_import", {"batch_id": batch, "candidate_index": 0, "destination": str(self.out), **params})

        first = capture("b1", "one")
        self.assertEqual(first["status"], "imported")
        self.assertEqual(capture("b2", "two")["status"], "imported", "another token can be another file")
        again = capture("b3", "one")
        self.assertEqual((again["status"], again["existing_task_id"]), ("duplicate", first["task"]["id"]))
        self.assertEqual(capture("b4", "one", add_anyway=True)["status"], "imported")
        self.assertNotIn("token", first["task"]["source_url"])


class JoiningAndCleaningTests(Case):
    def test_the_same_name_and_size_elsewhere_is_only_suggested(self):
        first = self.add(display_name="tool.zip", size=1000)
        self.put(first["id"], "needs_user", user_action="captcha", size=1000)
        self.assertNotIn("same_file", self.add("https://pixeldrain.com/u/madeup02", display_name="tool.zip", size=1001))
        second = self.add("https://pixeldrain.com/u/madeup01", display_name="tool.zip", size=1000)
        self.assertEqual(second["same_file"], {"task_id": first["id"], "name": "tool.zip", "host": "files.example"})
        self.assertEqual(self.service.store.get(first["id"]).alternate_urls, [], "nothing happens by itself")
        self.service.dispatch("use_as_other_host", {"id": second["id"], "into": first["id"]})
        joined = self.service.store.get(first["id"])
        self.assertEqual(joined.alternate_urls, [{"url": "https://pixeldrain.com/u/madeup01"}])
        self.assertEqual(joined.user_challenge["other_hosts"], ["pixeldrain.com"])
        self.assertIsNone(self.service.store.get(second["id"]))
        self.assertEqual(self.add("https://pixeldrain.com/u/madeup01")["duplicate"]["existing_task_id"], first["id"])

    def copies(self, *states):
        ids = []
        for state, done in states:
            task = self.add(add_anyway=True, display_name="tool.zip")
            self.put(task["id"], state, completed_bytes=done, browser_context={}, display_name="tool.zip")
            ids.append(task["id"])
        return ids

    def test_cleaning_keeps_the_copy_that_is_furthest_along(self):
        little, most, none = self.copies(("paused", 10), ("failed", 90), ("queued", 0))
        self.assertEqual(set(self.service.dispatch("duplicate_tasks")["ids"]), {little, none})
        partial = self.out / "tool.zip.part"
        partial.write_bytes(b"x" * 90)
        self.assertEqual(self.service.dispatch("remove_duplicate_tasks", {"ids": [little, none]}), {"removed": sorted([little, none])})
        self.assertEqual([t.id for t in self.service.store.list()], [most])
        self.assertTrue(partial.exists(), "the kept copy needs it")

    def test_cleaning_never_deletes_a_finished_file(self):
        _first, _second, waiting = self.copies(("completed", 4), ("completed", 4), ("paused", 9))
        (self.out / "tool.zip").write_bytes(b"done")
        ids = self.service.dispatch("duplicate_tasks")["ids"]
        self.assertEqual(len(ids), 2)
        self.assertIn(waiting, ids)
        self.service.dispatch("remove_duplicate_tasks", {"ids": ids})
        self.assertEqual(self.count(), 1)
        self.assertEqual((self.out / "tool.zip").read_bytes(), b"done")

    def test_cleaning_removes_only_what_was_shown_and_still_is_a_copy(self):
        _one, two = self.copies(("paused", 1), ("paused", 2))
        other = self.add("https://files.example/other.zip")["id"]
        self.assertEqual(self.service.dispatch("remove_duplicate_tasks", {"ids": [two, other]}), {"removed": []})
        self.assertEqual(self.count(), 3)


@unittest.skipUnless(find_transfer_core(), "transfer-core is not built")
class OnDiskTests(Case):
    def test_same_name_from_two_links_and_a_second_copy_all_stay_on_disk(self):
        data = {"/a/tool.bin": b"a" * 5000, "/b/tool.bin": b"b" * 7000}

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = data[self.path]
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command == "GET":
                    self.wfile.write(body)

            do_HEAD = do_GET

            def log_message(self, *_args):
                return

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.service._engine_paused = False
        base = f"http://127.0.0.1:{server.server_port}"

        def fetch(path, **params):
            task = self.add(base + path, **params)
            self.service.dispatch("download_task", {"id": task["id"]})
            wait_until(lambda: self.service.store.get(task["id"]).state in {"completed", "failed", "needs_user"}, timeout=30)
            return self.service.store.get(task["id"])

        self.assertEqual(fetch("/a/tool.bin").state, "completed")
        other = fetch("/b/tool.bin")
        self.assertEqual(other.state, "completed", other.error)
        on_disk = sorted(p.read_bytes() for p in self.out.iterdir())
        self.assertEqual(on_disk, sorted(data.values()))
        self.assertIn("duplicate", self.add(base + "/a/tool.bin"))
        copy = fetch("/a/tool.bin", add_anyway=True)
        self.assertEqual(copy.state, "completed", copy.error)
        self.assertEqual(sum(p.read_bytes() == data["/a/tool.bin"] for p in self.out.iterdir()), 2)


if __name__ == "__main__":
    unittest.main()

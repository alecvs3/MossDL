"""A pressed button that leads to several links: one package when they are the parts of one file, else separate links."""
import asyncio
import http.server
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from engine import page_visit
from engine.errors import NeedsUser
from engine.followed_parts import parts_behind, with_parts
from engine.service import EngineService
from engine.shortlink_resolver import HopResult, RecursiveShortlinkResolver
from tests.unit.test_page_behind_check import FileServer

HOST = "https://files.example"
PAGE = "https://news.example/release"


class Plugins:
    """A host whose links carry only an id; its plugin knows the names."""

    def __init__(self, names=(), describes=True):
        self.names, self.describes = {f"{HOST}/{i}": n for i, n in enumerate(names, 1)}, describes

    def provider_for(self, _url):
        return "files"

    def can_describe(self, _provider):
        return self.describes

    def describe(self, url):
        name = self.names[url]
        names = name if isinstance(name, list) else [name]
        return [SimpleNamespace(display_name=n, size=1024 ** 2, metadata={}) for n in names]


def followed(links, chosen=0, **more):
    return {"final_url": links[chosen], "direct_url": None, "captcha": False, "plugin_provider": "files", "links": links, **more}


def ids(count):
    return [f"{HOST}/{i}" for i in range(1, count + 1)]


class Parts(unittest.TestCase):
    def numbers(self, names, **options):
        items = parts_behind(Plugins(names, **options), followed(ids(len(names))))
        return [(item.filename_hint, item.multipart_part, item.multipart_total) for item in items if item.is_multipart], items

    def test_one_link_is_left_exactly_as_it_was(self):
        for links in ([], ids(1)):
            result = followed(links or ids(1)) | {"links": links}
            self.assertIs(with_parts(Plugins(["Moss.part1.rar"]), result), result)

    def test_a_file_already_reached_is_left_as_it_was(self):
        result = followed(ids(2), direct_url="https://cdn.example/a.zip")
        self.assertIs(with_parts(Plugins(["a.zip", "b.zip"]), result), result)

    def test_named_parts_become_one_package_in_order(self):
        package, items = self.numbers(["Moss.Trail.part2.rar", "Moss.Trail.part1.rar", "Moss.Trail.part3.rar"])
        self.assertEqual(package, [(f"Moss.Trail.part{n}.rar", n, 3) for n in (1, 2, 3)])
        self.assertEqual({(i.package_name, i.mirror_host, i.size_hint) for i in items}, {(items[0].package_name, "files.example", "1.0 MB")})
        self.assertEqual(items[0].target_url, f"{HOST}/2")

    def test_names_in_the_addresses_need_no_lookup(self):
        links = [f"{HOST}/f/x{n}/Moss.part{n}.rar.html" for n in (1, 2)]
        plugins = Plugins(describes=False)
        self.assertEqual([i.multipart_part for i in parts_behind(plugins, followed(links)) if i.is_multipart], [1, 2])

    def test_sets_whose_first_or_last_file_has_no_number(self):
        self.assertEqual([p[1] for p in self.numbers(["Moss.r00", "Moss.rar", "Moss.r01"])[0]], [1, 2, 3])
        self.assertEqual([p[0] for p in self.numbers(["Moss.zip", "Moss.z01", "Moss.z02"])[0]], ["Moss.z01", "Moss.z02", "Moss.zip"])
        self.assertEqual([p[1] for p in self.numbers(["Moss.7z.001", "Moss.7z.002"])[0]], [1, 2])

    def test_anything_doubtful_is_listed_as_separate_links(self):
        for names in (["Moss.part1.rar", "Moss.part3.rar"], ["Moss.part2.rar", "Moss.part3.rar"], ["Moss.r00", "Moss.r01"],
                      ["Moss.z01", "Moss.z02"], ["Moss.part1.rar", "Fern.part2.rar"], ["Moss.part1.rar", "Moss.part2.rar", "notes.zip"],
                      ["Moss.zip", "Fern.zip"], [["Moss.part1.rar", "Moss.part2.rar"], "Moss.part2.rar"]):
            package, items = self.numbers(names)
            self.assertEqual((package, len(items)), ([], len(names)), names)

    def test_links_without_names_are_listed_and_not_guessed(self):
        package, items = self.numbers(["Moss.part1.rar", "Moss.part2.rar"], describes=False)
        self.assertEqual((package, [i.target_url for i in items], items[0].filename_hint), ([], ids(2), ""))

    def test_the_same_file_twice_is_one_file(self):
        self.assertEqual(self.numbers(["Moss.zip", "Moss.zip"])[1], [])


class Download(unittest.TestCase):
    """The page behind a download offers several links."""

    def press(self, names, chosen=0, times=1):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        service = EngineService(folder.name)
        self.addCleanup(service.close)
        service.dispatch("pause_engine")
        added = service.dispatch("add_task", {"url": "https://link.example/d/1", "destination": folder.name, "display_name": "Get it"})
        task = service.store.get(added["id"])
        solver = SimpleNamespace(follow_download_sync=lambda *_a, **_k: followed(ids(len(names)), chosen))
        with mock.patch("engine.followed_parts.file_details", return_value=self.lookup(names)):
            for _ in range(times):
                url = asyncio.run(page_visit.press_through(task, PAGE, [SimpleNamespace(strategy="page_needs_press", captcha_encountered=False)],
                                                           "", solver, service=service))
        return service, task, url

    def lookup(self, names):
        from engine.file_details import FileDetails
        found = FileDetails(Plugins(names))
        self.addCleanup(found.close)
        return found

    def test_every_part_is_added_once_in_one_package_and_folder(self):
        service, task, url = self.press(["Moss.part1.rar", "Moss.part2.rar", "Moss.part3.rar"], chosen=1, times=2)
        tasks = sorted(service.store.list(), key=lambda t: t.package_part_number)
        self.assertEqual([(t.display_name, t.package_part_number, t.package_part_count) for t in tasks],
                         [(f"Moss.part{n}.rar", n, 3) for n in (1, 2, 3)])
        self.assertEqual((url, tasks[1].id, tasks[1].source_url), (f"{HOST}/2", task.id, "https://link.example/d/1"))
        self.assertEqual(len({(t.package_key, t.destination) for t in tasks}), 1)
        self.assertTrue(tasks[0].destination.endswith("Moss"), tasks[0].destination)
        self.assertTrue(service._is_shortlink_part(task))
        self.assertFalse(service._is_shortlink_part(tasks[0]))

    def test_separate_files_stop_and_say_so(self):
        with self.assertRaises(NeedsUser) as stopped:
            self.press(["Moss.part1.rar", "Moss.part3.rar"])
        self.assertIn("it offers 2 links that are not the complete parts of one file", str(stopped.exception))

    def test_explore_gets_the_parts_with_the_follow(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            service = EngineService(folder)
            try:
                with mock.patch("engine.browser_solver.solver_daemon.follow_download_sync", return_value=followed(ids(2))), \
                        mock.patch("engine.followed_parts.file_details", return_value=self.lookup(["Moss.part1.rar", "Moss.part2.rar"])):
                    result = service.dispatch("follow_download", {"url": PAGE})
            finally:
                service.close()
        self.assertEqual([(p["is_multipart"], p["multipart_part"], p["target_url"]) for p in result["parts"]],
                         [(True, n, f"{HOST}/{n}") for n in (1, 2)])

    def test_a_single_link_adds_nothing(self):
        service, task, url = self.press(["Moss.zip"])
        self.assertEqual((url, len(service.store.list()), task.package_key, task.display_name), (f"{HOST}/1", 1, None, "Get it"))

    def test_all_parts_download_when_the_page_opened_the_second(self):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FileServer)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        links = [f"http://127.0.0.1:{server.server_port}/Moss.part{n}.rar" for n in (1, 2, 3)]
        chain = mock.AsyncMock(side_effect=lambda url, *_a, **_k: (
            (PAGE, [HopResult(1, url, PAGE, "page_needs_press")]) if "link.example" in url else (url, [])))
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder, \
                mock.patch.object(RecursiveShortlinkResolver, "resolve_chain", chain), \
                mock.patch("engine.browser_solver.solver_daemon.follow_download_sync", return_value=followed(links, 1)):
            service = EngineService(folder)
            try:
                service.dispatch("add_task", {"url": "https://link.example/d/1", "destination": folder})
                service.dispatch("resume_engine")
                deadline = time.monotonic() + 40
                while time.monotonic() < deadline:
                    tasks = service.store.list()
                    if len(tasks) == 3 and all(t.state in {"completed", "failed", "needs_user"} for t in tasks):
                        break
                    time.sleep(0.1)
                states = sorted((t.display_name, t.state, t.error) for t in service.store.list())
                files = sorted(p.name for p in Path(folder, "Moss").glob("*.rar"))
            finally:
                service.close()
        self.assertEqual([s[:2] for s in states], [(f"Moss.part{n}.rar", "completed") for n in (1, 2, 3)], states)
        self.assertEqual(files, [f"Moss.part{n}.rar" for n in (1, 2, 3)])


if __name__ == "__main__":
    unittest.main()

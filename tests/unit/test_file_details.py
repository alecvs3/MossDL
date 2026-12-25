"""Real file names for links: which name wins, how lookups are limited, and that they only ever read."""
import json
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from engine import file_details as module
from engine import lookup_only
from engine.errors import NeedsUser, ProviderMappedError
from engine.file_details import PER_HOST, PER_REQUEST, TOTAL, FileDetails, explore_file_details, file_details, name_and_size
from engine.models import ResolvedItem
from engine.plugin_catalog import load_manifest
from engine.providers.page_details import details_from_page, file_name_in
from engine.title_scorer import (
    is_random_name, is_real_name, name_beats_link_text, only_names_the_host, readable_name, rename_item,
)

ROOT = Path(__file__).resolve().parents[2]
CASES = json.loads((ROOT / "tests" / "random_name_cases.json").read_text(encoding="utf-8"))
VIKING = "https://vikingfile.com/f/Qw7ErTy2Zx"
BUZZ = "https://buzzheavier.com/f/Ab12cdEfGhI="


def item(name="Star-Kart.rar", size=10, **more):
    return ResolvedItem("fake", VIKING, name, name, size=size, **more)


class Plugins:
    def __init__(self, describe=lambda url: [item()], can=True):
        self._describe, self._can, self.asked = describe, can, []

    def provider_for(self, url): return url.split("/")[2]
    def can_describe(self, provider): return self._can
    def resolve(self, *_): raise AssertionError("a lookup must not resolve a download")
    enumerate = resolve

    def describe(self, url):
        self.asked.append(url)
        return self._describe(url)


class NameOrder(unittest.TestCase):
    def test_reported_name_beats_link_text(self):
        self.assertTrue(name_beats_link_text("Star-Kart.rar", VIKING, "link"))

    def test_typed_name_and_older_tasks_are_kept(self):
        self.assertFalse(name_beats_link_text("Star-Kart.rar", VIKING, ""))

    def test_link_text_beats_an_id_a_plugin_made_up(self):
        for made_up in ("viking_Qw7ErTy2Zx", "Qw7ErTy2Zx", "download", "download.bin", ""):
            self.assertFalse(name_beats_link_text(made_up, VIKING, "link"), made_up)
        self.assertFalse(is_real_name("google-drive-1Ab_C-d", "https://drive.google.com/file/d/1Ab_C-d/view"))
        self.assertTrue(is_real_name("Star-Kart.rar", "https://megaup.net/ab12/Star-Kart.rar"))

    def test_text_that_only_names_the_host_or_the_button(self):
        for text in ("buzzheavier", "BuzzHeavier", "buzzheavier.com", "Direct link", "Download", "Mirror 1",
                     "Download from MegaUp", "pixeldrain.com pixeldrain.com"):
            self.assertTrue(only_names_the_host(text, BUZZ, ["megaup.net"]), text)
        self.assertTrue(only_names_the_host("ViKiNG", VIKING))
        for text in ("Star Kart", "Heavy Rain", "Star Kart Free Download", "Setup v1.2", "Part 1"):
            self.assertFalse(only_names_the_host(text, BUZZ, ["megaup.net"]), text)
        self.assertTrue(is_real_name("Mega.rar", "https://mega.nz/file/abcd"), "a file may share its host's name")

    def test_random_and_real_names(self):
        for name in CASES["random"]:
            self.assertTrue(is_random_name(name), name)
        for name in CASES["real"]:
            self.assertFalse(is_random_name(name), name)

    def test_release_name_keeps_the_ending_that_unpacks(self):
        for release, name, wanted in CASES["readable"]:
            self.assertEqual(readable_name(release, name), wanted)

    def test_renamed_file_is_not_put_in_a_folder_named_after_it(self):
        file = item()
        rename_item(file, "Game.rar")
        self.assertEqual((file.display_name, file.relative_path), ("Game.rar", "Game.rar"))
        inside = ResolvedItem("fake", VIKING, "a.rar", "Season 1/a.rar")
        rename_item(inside, "b.rar")
        self.assertEqual(inside.relative_path, "Season 1/b.rar")
        started = item()
        rename_item(started, "ViKiNG.rar", r"C:\downloads\Star-Kart.rar")
        self.assertEqual(started.relative_path, "Star-Kart.rar")


class Lookups(unittest.TestCase):
    def test_limits_per_host_and_in_total(self):
        lock, now, most, gate = threading.Lock(), {}, {"host": 0, "all": 0}, threading.Event()

        def describe(url):
            host = url.split("/")[2]
            with lock:
                now[host] = now.get(host, 0) + 1
                most["host"], most["all"] = max(most["host"], now[host]), max(most["all"], sum(now.values()))
            gate.wait(5)
            with lock:
                now[host] -= 1
            return [item()]

        details = FileDetails(Plugins(describe))
        answers = [details.ask(f"https://h{h}.test/f/{n}") for h in range(4) for n in range(5)]
        time.sleep(0.1)
        gate.set()
        self.assertTrue(all(a.result(10) for a in answers))
        self.assertEqual(most, {"host": PER_HOST, "all": TOTAL})
        details.close()

    def test_answers_and_failures_are_kept_then_expire(self):
        clock = SimpleNamespace(now=0.0)
        plugins = Plugins(lambda url: [item()] if "good" in url else 1 / 0)
        details = FileDetails(plugins, clock=lambda: clock.now)
        self.assertEqual(details.ask("https://a.test/good").result(5)["size"], 10)
        self.assertIsNone(details.ask("https://b.test/bad").result(5))
        self.assertEqual(details.known("https://a.test/good")[1]["name"], "Star-Kart.rar")
        self.assertEqual(details.known("https://b.test/bad"), (True, None))
        clock.now = 11 * 60
        self.assertFalse(details.known("https://b.test/bad")[0])
        self.assertTrue(details.known("https://a.test/good")[0])
        clock.now = 31 * 60
        self.assertFalse(details.known("https://a.test/good")[0])

    def test_a_refusal_rests_the_host_for_lookups_and_is_not_a_fault_of_ours(self):
        for refusal in (NeedsUser("check", "turnstile"), ProviderMappedError("rejected", "authentication_required", 403)):
            def describe(url, refusal=refusal):
                raise refusal
            plugins, logged = Plugins(describe), []
            details = FileDetails(plugins)
            with mock.patch.object(module.telemetry_bus, "record", side_effect=lambda **k: logged.append(k)):
                details.ask("https://a.test/1").result(5)
                details.ask("https://a.test/2").result(5)
            self.assertEqual(plugins.asked, ["https://a.test/1"])
            self.assertEqual({k["level"] for k in logged}, {"INFO"})
            self.assertTrue(logged[0]["context"]["why"])
            self.assertEqual(details.refusal("https://a.test/3"), "host_refused_lately")
            self.assertEqual(details.refusal("https://b.test/3"), "")

    def test_a_fault_of_ours_is_a_warning(self):
        logged = []
        with mock.patch.object(module.telemetry_bus, "record", side_effect=lambda **k: logged.append(k)):
            FileDetails(Plugins(lambda url: 1 / 0)).ask("https://a.test/1").result(5)
        self.assertEqual([k["level"] for k in logged], ["WARN"])

    def test_a_deleted_file_does_not_rest_its_host(self):
        def describe(url):
            raise ProviderMappedError("gone", "not_found", 404)
        details = FileDetails(Plugins(describe))
        details.ask("https://a.test/1").result(5)
        self.assertEqual(details.refusal("https://a.test/2"), "")

    def test_a_lookup_leaves_health_and_download_limits_alone(self):
        from engine.plugins import PluginRegistry
        self.assertLess(PER_HOST, 3, "a plugin has three workers; one stays free for a download")
        worker, given = mock.Mock(), []
        worker.call.side_effect = ProviderMappedError("rejected", "authentication_required", 403)
        registry = SimpleNamespace(
            provider_for=lambda url: "buzzheavier", can_describe=lambda p: True, _clearance_for=lambda p: None,
            _pool=lambda p: SimpleNamespace(acquire=lambda timeout: worker, release=given.append))
        # Anything else describe() touched, such as health or the resource manager, would be an AttributeError.
        with self.assertRaises(ProviderMappedError):
            PluginRegistry.describe(registry, BUZZ)
        self.assertEqual(given, [worker])

    def test_folder_is_named_with_its_file_count(self):
        files = [ResolvedItem("fake", VIKING, n, f"Season 1/{n}", size=5, metadata={"type": "file"}) for n in ("a.mkv", "b.mkv")]
        found = FileDetails(Plugins(lambda url: files)).ask(VIKING).result(5)
        self.assertEqual((found["size"], found["files"], found["kind"]), (10, 2, ""))
        self.assertTrue(found["name"])

    def test_rpc_answers_at_once_and_reports_the_rest_as_events(self):
        gate, told, plugins = threading.Event(), [], Plugins()
        plugins._describe = lambda url: gate.wait(5) and [item()]
        service = SimpleNamespace(plugins=plugins, _loop=SimpleNamespace(call_soon_threadsafe=lambda f, *a: f(*a)),
                                  events=SimpleNamespace(emit=lambda *a: told.append(a)))
        first = explore_file_details(service, {"urls": [VIKING, VIKING]})
        self.assertEqual(first, {"known": {}, "pending": [VIKING]})
        self.assertEqual(told, [])
        gate.set()
        file_details(plugins).ask(VIKING).result(5)
        for _ in range(50):
            if told:
                break
            time.sleep(0.02)
        self.assertEqual((told[0][0], told[0][2]["url"], told[0][2]["name"]), ("ExploreFileDetails", VIKING, "Star-Kart.rar"))
        self.assertIn(VIKING, explore_file_details(service, {"urls": [VIKING]})["known"])
        many = explore_file_details(service, {"urls": [f"https://h.test/{n}" for n in range(PER_REQUEST + 5)]})
        self.assertEqual(len(many["pending"]), PER_REQUEST)

    def test_a_score_belongs_to_the_page_the_name_confirms_and_is_not_cached(self):
        plugins = Plugins()
        service = SimpleNamespace(plugins=plugins)
        file_details(plugins).ask(VIKING).result(5)
        about = lambda title: {"title": title, "urls": [VIKING]}
        pages = {"https://games.test/star-kart/": about("Star Kart Free Download"), "https://games.test/doom/": about("Doom Free Download"),
                 "https://games.test/other/": {"title": "Star Kart", "urls": []}}
        answer = explore_file_details(service, {"urls": [VIKING], "pages": pages})["known"][VIKING]
        self.assertEqual(answer["scores"], {"https://games.test/star-kart/": 97})
        self.assertNotIn("scores", file_details(plugins).known(VIKING)[1])

    def test_a_host_without_a_cheap_lookup_is_never_asked(self):
        plugins = Plugins(can=False)
        self.assertEqual(name_and_size(plugins, VIKING), ("", None))
        self.assertEqual(plugins.asked, [])


class OnlyReads(unittest.TestCase):
    def test_neither_the_solver_nor_a_countdown_can_run(self):
        from engine.timer_scheduler import timer_scheduler
        with lookup_only.lookup_only():
            from engine.browser_solver import solver_daemon
            with self.assertRaises(lookup_only.LookupRefused):
                solver_daemon.solve_challenge_sync(VIKING)
            with self.assertRaises(lookup_only.LookupRefused):
                timer_scheduler.wait_for_sync("h", "f")
        self.assertNotIsInstance(timer_scheduler.wait_for_sync, lookup_only._Refuses)
        from engine import browser_solver
        self.assertNotIsInstance(browser_solver.solver_daemon, lookup_only._Refuses)

    def test_worker_guards_every_describe_call(self):
        worker = (ROOT / "engine" / "plugin_worker.py").read_text(encoding="utf-8")
        self.assertRegex(worker, r'if method == "describe":\s+from \.lookup_only import lookup_only\s+with lookup_only\(\):')

    def test_hosts_whose_download_spends_something_do_not_describe_by_resolving(self):
        # resolve() on these starts a wait, a check, a token or a free download.
        spends = {"vikingfile", "datanodes", "1fichier", "nitroflare", "ddownload", "megaup", "rapidgator", "send_now", "rootz",
                  "fuckingfast", "buzzheavier", "filester", "cyberfile", "iceyfile", "sharemods", "modsbase", "modsfile",
                  "modsfire", "simfileshare", "wetransfer", "workupload", "transfernow", "gofile", "doodstream", "bunkr"}
        for path in (ROOT / "plugins").glob("*/manifest.jsonc"):
            manifest = load_manifest(path.parent)
            if manifest["id"] in spends:
                self.assertNotEqual((manifest.get("hooks") or {}).get("describe"), "resolve", manifest["id"])


class PageNames(unittest.TestCase):
    def test_names_in_titles(self):
        for title, name in {
            "Star-Kart.rar - Host.to": "Star-Kart.rar", "Download Game.part1.rar | Files": "Game.part1.rar",
            "Just a moment...": "", "host.com - Free Cloud Storage": "", "Welcome": "",
        }.items():
            self.assertEqual(file_name_in(title), name, title)

    def test_size_only_when_written_beside_the_name(self):
        self.assertEqual(details_from_page("<title>a.zip - Host</title><p>a.zip</p><span>1.5 MB</span>"), ("a.zip", 1572864))
        self.assertEqual(details_from_page("<title>a.zip - Host</title><p>Up to 5 GB free</p>"), ("a.zip", None))


if __name__ == "__main__":
    unittest.main()

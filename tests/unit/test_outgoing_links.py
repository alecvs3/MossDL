"""Outgoing-link scripts and followed links that lead back (addresses from saved pages; no network)."""
from __future__ import annotations

import asyncio
import base64
import unittest
import urllib.parse
from unittest.mock import MagicMock, patch

from engine.explore_auth import ExploreAuth
from engine.explore_orchestrator import orchestrate_explore
from engine.outgoing_links import led_back, outgoing_target, redirect_target
from engine.shortlink_resolver import RecursiveShortlinkResolver
from engine.shortlink_rules import SpecializedRuleRegistry

PAGE = "https://getrockmusic.net/91656-autumns-child-mercury-maze.html"
GO = "https://getrockmusic.net/index.php?do=go&url=aHR0cHM6Ly90dXJib2JpdC5uZXQvMWxveHZ6dmRzenI1Lmh0bWw%3D"
TURBOBIT = "https://turbobit.net/1loxvzvdszr5.html"
# OpenSSL's "Salted__" header: really encrypted, so only the site can say where it leads.
ENCRYPTED = "https://flacmusic.info/index.php?do=go&encryptedurl=U2FsdGVkX180Y03Z0k8WQNjkQznB-WGQCX-Px01C&crc=f81739b4"
NITROFLARE = "https://nitroflare.com/view/483D3D2F05CBC85/a.zip"


class Reads(unittest.TestCase):
    def test_every_way_of_writing_the_address(self):
        target = "https://host.example/f/a?x=1&y=2"
        quoted = urllib.parse.quote(target, safe="")
        coded = base64.b64encode(target.encode()).decode()
        for url in (
            f"https://site.example/index.php?do=go&url={urllib.parse.quote(coded)}",
            f"https://site.example/engine/go.php?url={coded.rstrip('=')}",
            f"https://site.example/away.php?to={quoted}",
            f"https://site.example/out.php?id=7&u={urllib.parse.quote(quoted)}",
            f"https://site.example/go.php?url={target}",
            f"https://site.example/leech_out.php?a:{coded}",
            f"https://site.example/redirect/?link={base64.urlsafe_b64encode(target.encode()).decode()}",
        ):
            with self.subTest(url):
                self.assertEqual(outgoing_target(url), target)
        self.assertEqual(outgoing_target(GO), TURBOBIT)

    def test_what_is_not_accepted(self):
        for url in (
            ENCRYPTED, "https://site.example/go.php?url=/local/page", "https://site.example/go.php?url=javascript:alert(1)",
            "https://site.example/go.php?url=http://127.0.0.1/x", "https://site.example/go.php?url=https://user:pw@h.example/x",
            "https://site.example/go.php?url=https://www.site.example/home", "https://site.example/index.php?do=search&url=https://h.example/x",
            "https://site.example/proxy?url=https://h.example/x", "https://site.example/download.php?url=https://h.example/x",
        ):
            with self.subTest(url):
                self.assertIsNone(outgoing_target(url))

    def test_the_resolver_reads_them_too(self):
        url = "https://site.example/go.php?url=https://pixeldrain.com/a.zip"
        final, hops = asyncio.run(RecursiveShortlinkResolver().resolve_chain(url))
        self.assertEqual((final, hops[0].strategy), ("https://pixeldrain.com/a.zip", "param_extract"))

    def test_ouo_quick_links_are_not_rewritten(self):
        self.assertIsNone(SpecializedRuleRegistry().match_and_bypass("https://ouo.io/qs/RfFOqTB9"))


class LedBack(unittest.TestCase):
    def test_home_page_and_source_page(self):
        self.assertIn("home page", led_back(GO, "https://getrockmusic.net/", PAGE))
        self.assertIn("home page", led_back(GO, "https://www.getrockmusic.net/index.php", PAGE))
        self.assertIn("page it was on", led_back(GO, PAGE + "#top", PAGE))

    def test_ordinary_pages(self):
        for asked, ended, source in (
            (GO, TURBOBIT, PAGE), ("https://a.example/", "https://a.example/", PAGE), (PAGE + "#files", PAGE, PAGE),
            (GO, "https://getrockmusic.net/", ""), ("https://short.example/x", "https://project.example/", PAGE),
        ):
            with self.subTest(ended):
                self.assertIsNone(led_back(asked, ended, source))


class Answer:
    def __init__(self, status=200, location="", url="", body=""):
        self.status, self.headers = status, {"Location": location} if location else {}
        self._url, self._body = url, body.encode()

    def geturl(self): return self._url
    def read(self, _limit=-1): return self._body
    def close(self): pass
    def __enter__(self): return self
    def __exit__(self, *_): return None


class Explore(unittest.TestCase):
    def explore(self, url, *, redirect=None, page=None, **options):
        with patch("engine.http_client.request", return_value=redirect) as self.asked, \
                patch("engine.explore_orchestrator.route_http.urlopen", return_value=page) as self.opened:
            return orchestrate_explore(url, source_url=PAGE, **options)

    def test_a_readable_link_gives_its_file_host_without_opening_anything(self):
        result = self.explore(GO)
        row, = result["elements"]
        self.assertEqual((row["target_url"], row["host"], row["followable"], result["terminal"]), (TURBOBIT, "turbobit.net", True, False))
        self.asked.assert_not_called()
        self.opened.assert_not_called()

    def test_an_encrypted_link_is_asked_once_and_goes_to_the_plugin(self):
        plugins = MagicMock()
        plugins.provider_for.return_value = "nitroflare"
        plugins.has_operation.return_value = False
        plugins.resolve.return_value = []
        with patch.object(ExploreAuth, "http_headers", autospec=True, return_value={}) as headers:
            self.explore(ENCRYPTED, redirect=Answer(302, NITROFLARE), page=Answer(url=NITROFLARE, body="<p>x</p>"),
                         plugins=plugins, auth=ExploreAuth(cookies="session=secret"))
        self.asked.assert_called_once()
        self.assertFalse(self.asked.call_args.kwargs["allow_redirects"])
        plugins.resolve.assert_called_once_with(NITROFLARE)
        self.assertEqual([call.args[0].cookies for call in headers.call_args_list], ["session=secret", ""])

    def test_a_link_that_leads_home_says_so(self):
        home = '<a href="/a.zip">Another album</a>' * 3
        for options in ({"redirect": Answer(302, "/")},
                        {"redirect": Answer(403), "page": Answer(url="https://flacmusic.info/", body=home)}):
            result = self.explore(ENCRYPTED, **options)
            self.assertEqual((result["elements"], result["terminal"]), ([], True))
            self.assertIn("led back to the site's home page", result["terminal_reason"])

    def test_only_the_browser_was_sent_home(self):
        link = "https://getrockmusic.net/get/55"
        browser = MagicMock()
        browser.render_page_sync.return_value = {"html": '<title>Home</title><a href="/x">Album</a>' * 5, "final_url": "https://getrockmusic.net/",
                                                 "title": "GetRockMusic", "status": 200, "engine": "clearcote"}
        result = self.explore(link, page=Answer(url=TURBOBIT, body="<div id='app'></div>"), solver_daemon=browser)
        self.assertEqual([row["target_url"] for row in result["elements"]], [TURBOBIT])

    def test_a_script_that_only_leads_to_scripts_ends(self):
        chain = [Answer(302, f"https://s{n}.example/go.php?id=1") for n in range(9)]
        with patch("engine.http_client.request", side_effect=chain) as asked:
            result = orchestrate_explore("https://start.example/go.php?id=1", source_url=PAGE)
        self.assertEqual((asked.call_count, result["terminal"]), (4, True))

    def test_a_failed_request_leaves_the_link_to_the_crawl(self):
        with patch("engine.http_client.request", side_effect=OSError("down")):
            self.assertIsNone(redirect_target(ENCRYPTED, {}))


if __name__ == "__main__":
    unittest.main()

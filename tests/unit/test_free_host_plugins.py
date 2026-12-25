"""Free downloads on 1Fichier, Rootz, Send.now, DDownload and Rapidgator, and their names in Explore."""
from __future__ import annotations

import json
import time
import unittest
from unittest.mock import patch

from engine.errors import NeedsUser, ProviderMappedError
from engine.http_client import HttpResponseAdapter
from engine.link_protectors import ProtectedLink, as_elements, with_real_names
from engine.providers import ddownload
from engine.providers.cyberdrop_hosts import RootzProvider, SendNowProvider
from engine.providers.hosted import OneFichierProvider, parse_size, wait_seconds


def reply(body: str = "", status: int = 200, **headers: str) -> HttpResponseAdapter:
    return HttpResponseAdapter(body.encode(), status, "https://host.example/", {k.replace("_", "-"): v for k, v in headers.items()})


def serve(*replies: HttpResponseAdapter):
    return patch("engine.http_client.request", side_effect=list(replies))


class Hosts(unittest.TestCase):
    def fails(self, category: str, call, *replies):
        with serve(*replies), self.assertRaises(ProviderMappedError) as caught:
            call()
        self.assertEqual(caught.exception.category, category)
        return caught.exception

    def asks(self, action: str, call, *replies):
        with serve(*replies), self.assertRaises(NeedsUser) as caught:
            call()
        self.assertEqual(caught.exception.action, action)
        return caught.exception.challenge


class OneFichier(Hosts):
    URL = "https://1fichier.com/?orcc6oqwm8rl04fpjc0l&af=3506913"
    PAGE = ('<form id="f1" method="post"><span class="tier-name">Game.part1.rar</span><span class="tier-feat">10.74 Go</span>'
            "<button>Téléchargement gratuit</button></form><b>Temps d'attente</b>")

    def test_the_affiliate_tag_is_dropped_and_the_form_sent(self):
        linked = reply('<a href="https://img.1fichier.com/x">i</a><a class="ok" href="https://a-19.1fichier.com/c1293017130">Lancer</a>')
        with patch("engine.http_client.get", return_value=reply(self.PAGE)) as page, serve(linked) as form:
            item, = OneFichierProvider.resolve(self.URL)
        self.assertEqual(page.call_args.args[0], "https://1fichier.com/?orcc6oqwm8rl04fpjc0l")
        self.assertEqual(form.call_args.args, ("POST", "https://1fichier.com/?orcc6oqwm8rl04fpjc0l"))
        self.assertEqual((item.display_name, item.direct_url, item.item_id),
                         ("Game.part1.rar", "https://a-19.1fichier.com/c1293017130", "orcc6oqwm8rl04fpjc0l"))
        self.assertEqual(item.metadata["max_segments"], 1)
        self.assertIsNone(item.size, "the page rounds the size")

    def test_the_wait_between_downloads_is_reported(self):
        notice = "vous devez attendre entre chaque téléchargement. Vous devez attendre encore 56 minutes ou souscrire"
        with patch("engine.http_client.get", return_value=reply(self.PAGE + notice)):
            error = self.fails("quota", lambda: OneFichierProvider.resolve(self.URL))
        self.assertEqual(error.retry_after, 56 * 60)


class Rootz(Hosts):
    URL = "https://www.rootz.so/d/oZpTc"
    RECORD = {"url": None, "fileName": "Game.part2.rar", "size": 10737418240, "fileId": "7bdb-1", "status": "active"}

    def run_with(self, record, *replies, call=RootzProvider.resolve):
        page = reply(r'[1,"{\"shortId\":\"oZpTc\",\"pageToken\":\"tok.en\"}"]')
        with patch("engine.http_client.get", return_value=page), serve(reply(json.dumps({"data": {**self.RECORD, **record}})), *replies) as self.request:
            return call(self.URL)

    def test_the_page_token_opens_the_file(self):
        item, = self.run_with({}, reply(status=302, Location="https://files.r2.cloudflarestorage.com/x?sig=1"))
        self.assertEqual((item.display_name, item.size, item.direct_url),
                         ("Game.part2.rar", 10737418240, "https://files.r2.cloudflarestorage.com/x?sig=1"))
        self.assertEqual({c.kwargs["headers"]["X-Page-Token"] for c in self.request.call_args_list}, {"tok.en"})

    def test_being_sent_back_to_the_page_is_not_a_file(self):
        with self.assertRaises(ProviderMappedError) as caught:
            self.run_with({}, reply(status=302, Location="/d/oZpTc?error=rate_limited&retry_after=90"))
        self.assertEqual((caught.exception.category, caught.exception.retry_after), ("rate_limited", 90))

    def test_listing_starts_no_download(self):
        item, = self.run_with({}, call=RootzProvider.enumerate)
        self.assertEqual((item.display_name, item.direct_url, self.request.call_count), ("Game.part2.rar", None, 1))


class SendNow(Hosts):
    URL = "https://send.now/ya5s1abyl8vm"
    PAGE = '<input type="hidden" name="op" value="download2"><input type="hidden" name="id" value="ya5s1abyl8vm">[URL=https://send.now/ya5s1abyl8vm]Game.part1.rar -  10737418240[/URL]'
    CHECK = '<form name="F1"><input type="hidden" name="op" value="download1"><div class="cf-turnstile" data-sitekey="0x4KEY"></div></form>'

    def opened(self, page, answer=None, secrets=None, call=SendNowProvider.resolve):
        with patch("engine.http_client.get", return_value=reply(page)), patch("engine.http_client.post", side_effect=answer or []):
            return call(self.URL, secrets)

    def test_name_and_exact_size(self):
        item, = self.opened(self.PAGE, call=SendNowProvider.enumerate)
        self.assertEqual((item.display_name, item.size), ("Game.part1.rar", 10737418240))

    def test_the_security_check_is_asked_for_and_its_answer_sent(self):
        with self.assertRaises(NeedsUser) as caught:
            self.opened(self.CHECK)
        self.assertEqual((caught.exception.action, caught.exception.challenge["site_key"]), ("turnstile", "0x4KEY"))
        answers = [reply(self.PAGE), reply(status=302, Location="https://dl1.usercdn.com/d/x/Game.part1.rar")]
        item, = self.opened(self.CHECK, answers, {"turnstile_token": "t"})
        self.assertEqual(item.direct_url, "https://dl1.usercdn.com/d/x/Game.part1.rar")

    def test_the_daily_limit_says_so(self):
        with self.assertRaises(ProviderMappedError) as caught:
            self.opened(self.PAGE, [reply("You've reached your download limit")])
        self.assertEqual(caught.exception.category, "quota")


class DDownload(Hosts):
    URL = "https://ddownload.com/jee3nbymycok/Game.part1.rar"
    PAGE = ('<h2 class="dk-dl-name" title="Game.part1.rar">x</h2><p class="dk-dl-size">10.00 GB</p><form name="F1" method="POST">'
            '<input type="hidden" name="op" value="download2"><input type="hidden" name="rand" value="r1">'
            '<span class="dk-countdown-num" id="dk2CountdownNum">30</span>'
            '<div class="cf-turnstile" data-sitekey="0x4KEY"></div></form>')

    def setUp(self):
        for name in ("arm", "wait_for_sync"):
            patcher = patch.object(ddownload.timer_scheduler, name)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    def pending(self):
        return self.asks("turnstile", lambda: ddownload.resolve(self.URL), reply(self.PAGE, Set_Cookie="srv=1; path=/"))

    def test_the_check_keeps_the_form_and_the_answer_completes_it(self):
        challenge = self.pending()
        state = challenge["_engine_continuation"]
        self.assertEqual((challenge["site_key"], state["cookies"]), ("0x4KEY", {"srv": "1"}))
        with serve(reply(status=302, Location="https://x.zeuscdn.org:183/d/a/Game.part1.rar")) as post:
            item, = ddownload.resolve(self.URL, {"turnstile_token": "t", "_provider_continuation": state})
        self.assertEqual((item.display_name, item.metadata["max_segments"]), ("Game.part1.rar", 1))
        self.assertEqual(post.call_args.kwargs["data"], {"op": "download2", "rand": "r1", "cf-turnstile-response": "t"})
        self.assertAlmostEqual(self.arm.call_args.args[2], 31, delta=1)

    def test_no_second_wait_once_the_time_has_passed(self):
        state = {**self.pending()["_engine_continuation"], "ready_unix_ns": time.time_ns() - 5_000_000_000}
        with serve(reply(status=302, Location="https://x.zeuscdn.org/d/a")):
            ddownload.resolve(self.URL, {"turnstile_token": "t", "_provider_continuation": state})
        self.arm.assert_not_called()

    def test_a_refused_answer_asks_again_with_the_new_form(self):
        state = self.pending()["_engine_continuation"]
        challenge = self.asks("turnstile", lambda: ddownload.resolve(self.URL, {"turnstile_token": "t", "_provider_continuation": state}),
                              reply(self.PAGE.replace("r1", "r2") + "Skipped countdown"))
        self.assertEqual((challenge["_engine_continuation"]["fields"]["rand"], challenge["response_reason"]), ("r2", "skipped_countdown"))

    def test_used_up_quota_and_deleted_files(self):
        error = self.fails("quota", lambda: ddownload.resolve(self.URL), reply("You have to wait 1 hour, 5 minutes, 9 seconds till next download"))
        self.assertEqual(error.retry_after, 3909)
        self.fails("not_found", lambda: ddownload.resolve(self.URL), reply("<h1>File Not Found</h1>"))


class ExploreNames(unittest.TestCase):
    def test_placeholder_rows_are_named_and_grouped(self):
        links = [ProtectedLink(f"send.now · file {n}", f"https://send.now/{n}") for n in (2, 1)] + [ProtectedLink("Readme.txt", "https://send.now/3")]
        asked = []
        named = with_real_names(links, lambda url: asked.append(url) or (f"Game.part{url[-1]}.rar", "10.0 GB"))
        self.assertEqual(sorted(asked), ["https://send.now/1", "https://send.now/2"])
        parts = [e for e in as_elements(named) if e.is_multipart]
        self.assertEqual([(e.text, e.multipart_part, e.size_hint) for e in parts], [("Game.part1.rar", 1, "10.0 GB"), ("Game.part2.rar", 2, "10.0 GB")])

    def test_a_failed_lookup_keeps_the_row(self):
        link = ProtectedLink("1fichier.com · file abc", "https://1fichier.com/?abc")
        self.assertEqual(with_real_names([link], lambda url: 1 / 0), [link])


class Texts(unittest.TestCase):
    def test_waits_and_sizes(self):
        self.assertIsNone(wait_seconds("Please wait before downloading. 30 seconds of music"))
        self.assertEqual(wait_seconds("You must wait 12 minutes"), 720)
        self.assertEqual((parse_size("4.11 GB"), parse_size("1,024 KB"), parse_size("none")), (int(4.11 * 1024**3), 1024**2, None))


if __name__ == "__main__":
    unittest.main()

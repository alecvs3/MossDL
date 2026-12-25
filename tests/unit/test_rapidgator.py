"""Rapidgator's free flow, with answers shaped like the ones the site gave on 2026-12-23."""
from __future__ import annotations

import json
import time
import unittest
from unittest.mock import patch

from engine.errors import NeedsUser, ProviderMappedError
from engine.http_client import HttpResponseAdapter
from engine.providers import rapidgator

URL = "https://rapidgator.net/file/0123456789abcdef0123456789abcdef/Album%26More.rar.html"
PAGE = ("<title>Download file Album&amp;More.rar</title>File size: <strong>96.5 MB</strong>"
        "<script>var secs = 120; var fid = 929785799; var LABELS = {ERROR: 'Error'};</script>")
CHECK = ('<form id="captchaform" action="/download/captcha" method="post">'
         '<div class="cf-turnstile" data-sitekey="0x4AAA" data-callback="captchaCallback"></div></form>')
LINK = ("<a href='https://help.rapidgator.net'>Support</a><p>Get a premium account and download at full speed!</p>"
        "<script>function getUrl() { return 'https://s35.rapidgator.net/download/cf273de2-d038'; }</script>")


def reply(body: str = "", status: int = 200, *cookies: str, **headers: str) -> HttpResponseAdapter:
    return HttpResponseAdapter(body.encode(), status, "https://rapidgator.net/", [*headers.items(), *(("Set-Cookie", c) for c in cookies)])


def started() -> HttpResponseAdapter:
    return reply(json.dumps({"state": "started", "sid": "ri5"}))

def done() -> HttpResponseAdapter:
    return reply('{"state":"done"}')


def error(code: str) -> HttpResponseAdapter:
    return reply(json.dumps({"state": "error", "code": code}))


class Rapidgator(unittest.TestCase):
    def setUp(self):
        for name in ("arm", "wait_for_sync"):
            patcher = patch.object(rapidgator.timer_scheduler, name)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    def run_with(self, *replies, call=rapidgator.resolve, secrets=None):
        with patch("engine.http_client.request", side_effect=list(replies)) as self.request:
            return call(URL, secrets)

    def fails(self, kind, *replies, secrets=None):
        with self.assertRaises(kind) as caught:
            self.run_with(*replies, secrets=secrets)
        return caught.exception

    def opened(self):
        return self.fails(NeedsUser, reply(PAGE, 200, "PHPSESSID=s1; path=/"), started(), done(), reply(CHECK))

    def answered(self, **changes):
        return {"turnstile_token": "tok", "_provider_continuation": {**self.opened().challenge["_engine_continuation"], **changes}}

    def test_name_and_size_need_one_request(self):
        item, = self.run_with(reply(PAGE), call=rapidgator.enumerate)
        self.assertEqual((item.display_name, item.size, item.direct_url), ("Album&More.rar", int(96.5 * 1024 ** 2), None))
        self.assertEqual(self.request.call_count, 1)

    def test_the_whole_wait_passes_before_the_check_and_its_session_goes_along(self):
        asked = self.opened()
        self.assertEqual((asked.action, asked.challenge["site_key"], asked.challenge["page_url"]),
                         ("turnstile", "0x4AAA", "https://rapidgator.net/download/captcha"))
        self.assertEqual(self.arm.call_args.args[2], 121)
        self.assertEqual(asked.challenge["cookies"], {"PHPSESSID": "s1"})
        self.assertEqual([call.args[1].split("?")[0].rsplit("/", 1)[-1] for call in self.request.call_args_list[1:]],
                         ["AjaxStartTimer", "AjaxGetDownloadLink", "captcha"])

    def test_an_answer_gives_the_file_in_the_same_session(self):
        item, = self.run_with(reply(LINK), secrets=self.answered())
        self.assertEqual(item.direct_url, "https://s35.rapidgator.net/download/cf273de2-d038")
        self.assertEqual((item.display_name, item.metadata["max_segments"], item.metadata["whole_file_only"]), ("Album&More.rar", 1, True))
        self.assertEqual(self.request.call_args.kwargs["data"]["DownloadCaptchaForm[verifyCode]"], "tok")
        self.assertEqual(self.request.call_args.kwargs["cookies"], {"PHPSESSID": "s1"})

    def test_a_refused_answer_asks_again_without_a_new_wait(self):
        secrets = self.answered()
        self.arm.reset_mock()
        again = self.fails(NeedsUser, reply(CHECK), secrets=secrets)
        self.assertEqual((again.action, again.challenge["response_reason"]), ("turnstile", "answer_not_accepted"))
        self.arm.assert_not_called()

    def test_an_expired_session_starts_over(self):
        secrets = self.answered(expires_unix_ns=time.time_ns() - 1)
        self.assertEqual(self.fails(NeedsUser, reply(PAGE), started(), done(), reply(CHECK), secrets=secrets).action, "turnstile")

    def test_limits_are_quotas_with_a_time(self):
        for said, seconds in (("Delay between downloads must be not less than 120 min.", 7200),
                              ("You have reached your daily downloads limit. Please, try later.", 21600)):
            refused = self.fails(ProviderMappedError, reply(PAGE), error(said))
            self.assertEqual((refused.category, refused.retry_after), ("quota", seconds), said)

    def test_a_visitor_over_the_limit_does_not_sit_through_the_wait(self):
        notice = "You have reached your hourly downloads limit. Please, try again later. Download restriction: 1 file per 90 minutes"
        refused = self.fails(ProviderMappedError, reply(PAGE + notice))
        self.assertEqual((refused.category, refused.retry_after, self.request.call_count), ("quota", 5400, 1))
        self.arm.assert_not_called()

    def test_premium_files_say_so(self):
        for said in ("You can download files up to 1 GB in free mode", "This file can be downloaded by premium only"):
            refused = self.fails(ProviderMappedError, reply(PAGE + said))
            self.assertEqual(refused.category, "provider_rejected", said)
            self.assertIn("premium required", str(refused))

    def test_deleted_and_changed_pages(self):
        self.assertEqual(self.fails(ProviderMappedError, reply("<h1>404 File not found</h1>")).category, "not_found")
        self.assertEqual(self.fails(NeedsUser, reply("<h1>New design</h1>")).challenge["reason"], "page_not_recognised")
        self.assertEqual(self.fails(NeedsUser, reply(PAGE), started(), done(), reply("<p>?</p>")).challenge["reason"], "check_not_recognised")
        self.assertEqual(self.fails(NeedsUser, reply("<h1>Home</h1>"), secrets=self.answered()).action, "browser_handoff")


if __name__ == "__main__":
    unittest.main()

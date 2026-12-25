"""NitroFlare's free flow, and file hosts whose page address looks like the file (saved or made-up answers only)."""
from __future__ import annotations

import json
import time
import unittest
from email.message import Message
from unittest.mock import patch

from engine.errors import NeedsUser, ProviderMappedError, ProviderUnavailable
from engine.http_client import HttpResponseAdapter
from engine.providers import nitroflare
from engine.providers.generic import GenericProvider

URL = "https://nitroflare.com/view/483D3D2F05CBC85/Mix%26Match.zip"
FREE_PAGE = ('<button id="beforeStartTimerBtn">Free Download</button><div id="CountDownTimer" data-timer="180"></div>'
             '<form id="startFreeDownload"><input type="hidden" name="method" value="fetchDownload" />'
             '<div class="h-captcha" data-sitekey="c38dc51d-key"></div></form><script>var timerSeconds = 120;</script>')
LINK = '<a id="download" class="b" href="https://s7.nitroflare.com/d/tick&amp;et/Mix.zip">Download</a>'


def reply(body: str = "", status: int = 200, **headers: str) -> HttpResponseAdapter:
    return HttpResponseAdapter(body.encode(), status, "https://nitroflare.com/", {k.replace("_", "-"): v for k, v in headers.items()})


def info(**changes) -> HttpResponseAdapter:
    record = {"status": "online", "name": "Mix&Match.zip", "size": "322114705", "premiumOnly": False, **changes}
    return reply(json.dumps({"type": "success", "result": {"files": {"483D3D2F05CBC85": record}}}))


class NitroFlare(unittest.TestCase):
    def setUp(self):
        for name in ("arm", "wait_for_sync"):
            patcher = patch.object(nitroflare.timer_scheduler, name)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    def run_with(self, *replies, call=nitroflare.resolve, secrets=None):
        with patch("engine.http_client.request", side_effect=list(replies)) as self.request:
            return call(URL, secrets)

    def fails(self, kind, *replies, secrets=None):
        with self.assertRaises(kind) as caught:
            self.run_with(*replies, secrets=secrets)
        return caught.exception

    def started(self, answer: str = "1"):
        return self.fails((NeedsUser, ProviderMappedError), info(), reply("page", Set_Cookie="PHPSESSID=s1; path=/"),
                          reply(FREE_PAGE), reply(answer))

    def ticket(self, **changes):
        return {**self.started().challenge["_engine_continuation"], **changes}

    def answered(self, *replies, **changes):
        return {"turnstile_token": "P1_x", "_provider_continuation": self.ticket(**changes)}

    def test_name_and_exact_size_need_one_request(self):
        item, = self.run_with(info(), call=nitroflare.enumerate)
        self.assertEqual((item.display_name, item.size, item.direct_url, item.item_id),
                         ("Mix&Match.zip", 322114705, None, "483D3D2F05CBC85"))
        self.assertEqual(self.request.call_count, 1)

    def test_deleted_and_premium_files_stop_before_the_page(self):
        gone = reply('{"type":"success","result":{"files":[]}}')
        self.assertEqual(self.fails(ProviderMappedError, gone).category, "not_found")
        error = self.fails(ProviderMappedError, info(premiumOnly=True))
        self.assertIn("premium required", str(error))
        self.assertEqual((error.category, self.request.call_count), ("provider_rejected", 1))

    def test_an_unreadable_api_answer_is_not_a_deleted_file(self):
        error = self.fails(ProviderUnavailable, reply("<html>Just a moment</html>"))
        self.assertNotIsInstance(error, ProviderMappedError)

    def test_the_ticket_starts_the_clock_and_asks_for_the_check(self):
        error = self.started()
        self.assertEqual((error.action, error.challenge["site_key"]), ("hcaptcha", "c38dc51d-key"))
        self.assertEqual(self.request.call_args.kwargs["data"], {"method": "startTimer", "fileId": "483D3D2F05CBC85"})
        self.assertEqual(self.request.call_args.kwargs["cookies"], {"PHPSESSID": "s1"})
        self.assertAlmostEqual(self.arm.call_args.args[2], 121 - 45, delta=1)

    def test_the_rest_of_the_wait_passes_before_the_answer_is_sent(self):
        secrets = self.answered(ready_unix_ns=time.time_ns() + 40 * 1_000_000_000)
        item, = self.run_with(reply(LINK), secrets=secrets)
        self.assertAlmostEqual(self.arm.call_args.args[2], 40, delta=1)
        self.assertEqual((item.direct_url, item.metadata["max_segments"]), ("https://s7.nitroflare.com/d/tick&et/Mix.zip", 1))
        self.assertEqual(self.request.call_args.kwargs["data"]["h-captcha-response"], "P1_x")
        self.assertEqual(self.request.call_args.kwargs["cookies"], {"PHPSESSID": "s1"})

    def test_a_refused_answer_asks_again_on_the_same_ticket(self):
        secrets = self.answered()
        error = self.fails(NeedsUser, reply("0The captcha wasn't entered correctly"), secrets=secrets)
        self.assertEqual((error.action, error.challenge["response_reason"]), ("hcaptcha", "answer_not_accepted"))
        self.assertEqual(error.challenge["_engine_continuation"], secrets["_provider_continuation"])

    def test_an_expired_ticket_is_opened_again(self):
        secrets = self.answered(expires_unix_ns=1)
        self.assertEqual(self.fails(NeedsUser, info(), reply(), reply(FREE_PAGE), reply("1"), secrets=secrets).action, "hcaptcha")

    def test_quota_is_reported_with_its_time(self):
        error = self.started("Free downloading is not possible. You have to wait 178 minutes to download your next file.")
        self.assertEqual((error.category, error.retry_after), ("quota", 178 * 60))

    def test_other_refusals_keep_the_sites_words(self):
        self.assertIn("premium required", str(self.started(
            "This file is available with Premium only. Reason: the file's owner disabled free downloads.")))
        self.assertEqual(self.started("VPN is not allowed").category, "provider_rejected")
        error = self.started("<b>All free slots are busy</b>")
        self.assertEqual(error.action, "browser_handoff")
        self.assertIn("All free slots are busy", str(error))

    def test_changed_pages_go_to_the_browser(self):
        self.assertEqual(self.fails(NeedsUser, info(), reply(), reply("<h1>New design</h1>")).challenge["reason"],
                         "free_page_not_recognised")
        for page in ("<h1>Welcome</h1>", '<a id="download" href="/payment">x</a>', '<a id="download" href="https://nitroflare.com/view/1">x</a>'):
            self.assertEqual(self.fails(NeedsUser, reply(page), secrets=self.answered()).action, "browser_handoff", page)


class PagesNamedLikeFiles(unittest.TestCase):
    """Hosts known to the engine but without a plugin."""

    def resolve(self, url: str, content_type: str):
        headers = Message()
        headers["Content-Type"] = content_type
        answer = unittest.mock.Mock(headers=headers, status=200, geturl=lambda: url)
        with patch("engine.route_http.urlopen", return_value=answer) as self.opened:
            return GenericProvider.resolve(url, {"allow_direct_fast_path": True})

    def test_the_page_is_not_taken_for_the_file(self):
        for host in ("katfile.com", "www.turbobit.net", "hexupload.net"):
            with self.subTest(host), self.assertRaises(NeedsUser) as caught:
                self.resolve(f"https://{host}/abcdefghijkl/sample.zip", "text/html; charset=UTF-8")
            self.assertEqual(caught.exception.action, "browser_handoff")

    def test_a_real_file_there_still_downloads(self):
        item, = self.resolve("https://katfile.com/abcdefghijkl/sample.zip", "application/zip")
        self.assertEqual(item.direct_url, "https://katfile.com/abcdefghijkl/sample.zip")

    def test_other_hosts_keep_the_fast_start(self):
        item, = self.resolve("https://cdn.example.org/sample.zip", "application/zip")
        self.assertTrue(item.metadata["direct_fast_path"])
        self.opened.assert_not_called()


if __name__ == "__main__":
    unittest.main()

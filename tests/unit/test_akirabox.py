"""AkiraBox's free flow, with answers shaped like the site's own (made-up file)."""
from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from engine.errors import NeedsUser, ProviderMappedError, ProviderUnavailable
from engine.http_client import HttpResponseAdapter
from engine.providers import akirabox

URL = "https://akirabox.com/abc123DEF456/file"
PAGE_URL = "https://akirabox.to/abc123DEF456/file"
LINK = "https://akirabox.com/download/e1.abcDEF/sample.rar"


def reply(body: object = "", status: int = 200, **headers: str) -> HttpResponseAdapter:
    text = body if isinstance(body, str) else json.dumps(body)
    return HttpResponseAdapter(text.encode(), status, "https://akirabox.to/", [*headers.items()])


def page(*, wait: int = 0, captcha: bool = True, **file: object) -> HttpResponseAdapter:
    shown = {"file": {"id": "abc123DEF456", "numericId": 4242, "name": "sample", "extension": "rar", "size": 123456789,
                      "kind": "file", "password": False, "trashedAt": None, **file},
             "viewer": {"signedIn": False, "owner": False}, "limits": {"waitSeconds": wait, "captcha": captcha}}
    flight = '7:["$","$L1b",null,' + json.dumps(shown, separators=(",", ":")) + "]\n"
    half = len(flight) // 2  # the site sends its data in pieces that can break anywhere
    pushes = "".join(f"<script>self.__next_f.push([1,{json.dumps(part)}])</script>" for part in (flight[:half], flight[half:]))
    return reply(f"<title>sample.rar — AkiraBox</title><script>self.__next_f.push([0])</script>{pushes}")


class AkiraBox(unittest.TestCase):
    def run_with(self, *replies, call=akirabox.resolve, secrets=None, url=URL):
        with patch("engine.http_client.request", side_effect=list(replies)) as self.request:
            return call(url, secrets)

    def fails(self, kind, *replies, **kwargs):
        with self.assertRaises(kind) as caught:
            self.run_with(*replies, **kwargs)
        return caught.exception

    def test_name_and_exact_size_need_one_request(self):
        item, = self.run_with(page(), call=akirabox.enumerate)
        self.assertEqual((item.display_name, item.size, item.item_id, item.direct_url), ("sample.rar", 123456789, "abc123DEF456", None))
        self.assertEqual([call.args[:2] for call in self.request.call_args_list], [("GET", PAGE_URL)])

    def test_odd_names(self):
        for file, name in (({"name": "a/b", "extension": "zip"}, "a_b.zip"), ({"name": "x.ZIP", "extension": "zip"}, "x.ZIP"),
                           ({"name": 'He said "hi"', "extension": ""}, 'He said "hi"')):
            self.assertEqual(self.run_with(page(**file), call=akirabox.enumerate)[0].display_name, name)

    def test_the_check_is_asked_for_on_the_files_page(self):
        asked = self.fails(NeedsUser, page())
        self.assertEqual((asked.action, asked.challenge["page_url"], self.request.call_count), ("turnstile", PAGE_URL, 1))

    def test_the_link_the_page_received_is_used_and_its_spent_answer_is_not(self):
        item, = self.run_with(page(), secrets={"direct_url": LINK, "turnstile_token": "spent"})
        self.assertEqual((item.direct_url, item.display_name, self.request.call_count), (LINK, "sample.rar", 1))

    def test_a_link_of_another_site_or_of_the_page_itself_is_not_the_file(self):
        for link in ("https://ads.invalid/x.exe", PAGE_URL, "http://akirabox.com/download/x", "https://notakirabox.com/download/x"):
            self.assertEqual(self.fails(NeedsUser, page(), secrets={"direct_url": link}).action, "turnstile", link)

    def test_an_answer_the_user_gives_is_sent_once(self):
        item, = self.run_with(page(), reply({"ok": True, "url": LINK, "preview": None}), secrets={"turnstile_token": "tok"})
        self.assertEqual(item.direct_url, LINK)
        call = self.request.call_args
        self.assertEqual((call.args, call.kwargs["json_data"]),
                         (("POST", "https://akirabox.to/api/files/abc123DEF456/download"), {"captcha": "tok"}))

    def test_a_refused_answer_asks_again(self):
        again = self.fails(NeedsUser, page(), reply({"ok": False, "error": "The check expired or failed. Please try again.", "captcha": True}, 403),
                           secrets={"turnstile_token": "old"})
        self.assertEqual((again.action, again.challenge["response_reason"]), ("turnstile", "answer_not_accepted"))

    def test_without_a_check_the_announced_wait_passes_first(self):
        with patch.object(akirabox.timer_scheduler, "arm") as arm, patch.object(akirabox.timer_scheduler, "wait_for_sync") as wait:
            self.run_with(page(wait=20, captcha=False), reply({"ok": True, "url": LINK}))
            self.assertEqual((arm.call_args.args[2], wait.call_count, self.request.call_args.kwargs["json_data"]), (20, 1, {}))
            self.assertEqual(self.fails(NeedsUser, page(wait=900, captcha=False)).challenge["reason"], "wait_too_long")

    def test_refusals_are_told_apart(self):
        for said, status, headers, category, seconds in (
            ("File not found.", 404, {}, "not_found", None),
            ("Download limit reached. Try again in 12 minutes.", 403, {}, "quota", 720),
            ("Slow down", 429, {"Retry-After": "90"}, "quota", 90),
            ("Only Premium members can download this file.", 403, {}, "provider_rejected", None),
            ("", 502, {}, "transient_network", None),
        ):
            with self.subTest(said or status):
                refused = self.fails(ProviderMappedError, page(captcha=False), reply({"ok": False, "error": said, "captcha": False}, status, **headers))
                self.assertEqual((refused.category, getattr(refused, "retry_after", None)), (category, seconds))

    def test_deleted_locked_and_changed_pages(self):
        self.assertEqual(self.fails(ProviderMappedError, reply("gone", 404)).category, "not_found")
        self.assertEqual(self.fails(NeedsUser, page(password=True)).challenge["reason"], "password")
        self.assertEqual(self.fails(NeedsUser, reply("<h1>New design</h1>")).challenge["reason"], "page_not_recognised")
        self.fails(ProviderUnavailable, url="https://akirabox.com/pricing")


if __name__ == "__main__":
    unittest.main()

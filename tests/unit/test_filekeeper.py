"""FileKeeper's free flow, with answers shaped like the ones the site gave on 2026-12-24."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from engine.errors import NeedsUser, ProviderMappedError
from engine.http_client import HttpResponseAdapter
from engine.providers import filekeeper

URL = "https://filekeeper.net/abc123def456/sample.rar"
FORM = "https://filekeeper.net/download"
LINK = "https://edge01.fetchio.cc/f/s0Jb9?sig=LAYE&ex=1798209786"


def reply(body: str = "", status: int = 200, *cookies: str, **headers: str) -> HttpResponseAdapter:
    return HttpResponseAdapter(body.encode(), status, FORM, [*headers.items(), *(("Set-Cookie", c) for c in cookies)])


def page(**changed: str) -> HttpResponseAdapter:
    data = {"countdown": "5", "code": "abc123def456", "referer": "", "rand": "", "method": "", "has-password": "false", "has-captcha": "false", **changed}
    shown = "\n".join(f'data-{key}="{value}"' for key, value in data.items())
    return reply(f'<div id="download-countdown" class="w-full"\n{shown}></div>'
                 '<p class="mt-1">File name</p>\n<p class="truncate" title="x">Among &amp; Us.rar</p>'
                 '<p>File size</p><p class="mt-1">660.4 MB</p>', 200, "affiliate=a1; path=/")


def moved(to: str = FORM, *cookies: str) -> HttpResponseAdapter:
    return reply("", 302, *cookies, Location=to)


OPEN = (moved(FORM, "file_code=abc123def456; path=/"),)


class FileKeeper(unittest.TestCase):
    def setUp(self):
        for name in ("arm", "wait_for_sync"):
            patcher = patch.object(filekeeper.timer_scheduler, name)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    def run_with(self, *replies, call=filekeeper.resolve, secrets=None):
        with patch("engine.http_client.request", side_effect=list(replies)) as self.request:
            return call(URL, secrets)[0]

    def test_the_wait_and_the_form_give_the_file(self):
        item = self.run_with(*OPEN, page(), moved(LINK))
        self.assertEqual((item.display_name, item.direct_url, item.item_id), ("Among & Us.rar", LINK, "abc123def456"))
        self.assertIsNone(item.size, "the page rounds the size")
        self.assertEqual(self.arm.call_args.args[:3], ("filekeeper.net", "abc123def456", 6))
        self.wait_for_sync.assert_called_once()
        sent = self.request.call_args
        self.assertEqual(sent.args, ("POST", FORM))
        self.assertEqual({k: sent.kwargs["data"][k] for k in ("op", "id", "down_direct")}, {"op": "download2", "id": "abc123def456", "down_direct": "1"})
        self.assertEqual(sent.kwargs["cookies"], {"file_code": "abc123def456", "affiliate": "a1"})
        self.assertNotIn("password", sent.kwargs["data"])

    def test_reading_the_name_starts_no_download(self):
        item = self.run_with(*OPEN, page(), call=filekeeper.enumerate)
        self.assertEqual((item.display_name, item.size, item.direct_url), ("Among & Us.rar", int(660.4 * 1024 ** 2), None))
        self.arm.assert_not_called()

    def test_a_deleted_file(self):
        with self.assertRaises(ProviderMappedError) as caught:
            self.run_with(*OPEN, reply("<h1>File Not Found</h1>", 404))
        self.assertEqual(caught.exception.category, "not_found")

    def test_a_stated_limit_is_waited_out(self):
        with self.assertRaises(ProviderMappedError) as caught:
            self.run_with(*OPEN, page(), reply("<p>You have to wait 1 hour, 5 minutes till next download</p>"))
        self.assertEqual((caught.exception.category, caught.exception.retry_after), ("quota", 3900))

    def test_a_premium_file(self):
        with self.assertRaises(ProviderMappedError) as caught:
            self.run_with(*OPEN, reply("<p>This file is available for Premium Users only</p>"))
        self.assertEqual(caught.exception.category, "provider_rejected")
        self.assertIn("premium", str(caught.exception))

    def asks(self, action, *replies, **options):
        with self.assertRaises(NeedsUser) as caught:
            self.run_with(*replies, **options)
        self.assertEqual(caught.exception.action, action)
        return caught.exception

    def test_a_password(self):
        self.asks("password", *OPEN, page(**{"has-password": "true"}))
        self.run_with(*OPEN, page(**{"has-password": "true"}), moved(LINK), secrets={"password": "p"})
        self.assertEqual(self.request.call_args.kwargs["data"]["password"], "p")
        self.asks("password", *OPEN, page(**{"has-password": "true"}), page(**{"has-password": "true"}), secrets={"password": "bad"})

    def test_anything_new_on_the_page_goes_to_the_browser(self):
        for replies, reason in (((page(**{"has-captcha": "true"}),), "check_not_recognised"), ((page(countdown="600"),), "wait_too_long"),
                                ((reply("<p>Welcome</p>"),), "page_not_recognised"), ((page(), page()), "page_not_recognised"),
                                ((page(), moved("https://filekeeper.net/login")), "page_not_recognised"),
                                ((moved("https://filekeeper.net/login"),), "unexpected_redirect")):
            with self.subTest(reason):
                self.assertEqual(self.asks("browser_handoff", *OPEN, *replies).challenge["reason"], reason)


if __name__ == "__main__":
    unittest.main()

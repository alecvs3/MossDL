"""MegaUp: file page, one Cloudflare check for the host, a short wait, then the file server."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from engine.captcha import AutomatedBrowserSolver, CaptchaChallenge, CaptchaType
from engine.errors import NeedsCaptcha, NeedsUser, ProviderMappedError
from engine.http_client import HttpResponseAdapter
from engine.providers import megaup

ID = "a" * 32
URL = f"https://megaup.net/{ID}/Example.part2.rar"
CHECK = "https://download.megaup.net/?url=opaque+token"
LINK = f"https://megaup.net/{ID}?pt=t0ken%3D"
CDN = f"https://e3.megaupdownup.org/{ID}/Example.part2.rar?download_token=x"
FILE_PAGE = f"<title>Example.part2.rar - MegaUp</title>Example.part2.rar (1.50 GB)<script>show(\"<a href='{CHECK}'>x</a>\")</script>"
LINK_PAGE = f"<title>Download Page - MegaUp</title><script>let countdownTime=0x6;var a=['{LINK}'];</script>"
CLEARED = {"cookies": {"cf_clearance": "c"}, "user_agent": "Browser/1", "task_id": "t"}


def reply(body: str | bytes = b"", status: int = 200, **headers: str) -> HttpResponseAdapter:
    body = body.encode() if isinstance(body, str) else body
    return HttpResponseAdapter(body, status, "", {k.replace("_", "-"): v for k, v in headers.items()})


def file_reply() -> HttpResponseAdapter:
    return reply(b"Rar!\x1a\x07", 206, content_type="application/x-rar-compressed", content_range="bytes 0-511/1610612736",
                 content_disposition='attachment; filename="Example.part2.rar"')

def challenge() -> HttpResponseAdapter:
    return reply("<title>Just a moment...</title>", 403, content_type="text/html")


class MegaUpTests(unittest.TestCase):
    def setUp(self) -> None:
        for target in ("arm", "wait_for_sync"):
            patcher = patch.object(megaup.timer_scheduler, target)
            setattr(self, target, patcher.start())
            self.addCleanup(patcher.stop)

    def run_with(self, *replies, secrets=None, call=megaup.resolve):
        with patch("engine.http_client.request", side_effect=list(replies)) as self.request:
            return call(URL, secrets)

    def test_a_cleared_host_gives_the_file_and_its_exact_size(self):
        item, = self.run_with(reply(FILE_PAGE), reply(LINK_PAGE), reply("", 302, Location=CDN), file_reply(), secrets=CLEARED)
        self.assertEqual((item.display_name, item.direct_url, item.size, item.item_id), ("Example.part2.rar", CDN, 1610612736, ID))
        calls = self.request.call_args_list
        self.assertEqual([c.args[1] for c in calls], [URL, CHECK, LINK, CDN])
        self.assertEqual({c.kwargs["headers"]["User-Agent"] for c in calls}, {"Browser/1"})
        self.assertEqual(calls[1].kwargs["cookies"], {"cf_clearance": "c"})
        self.assertEqual({c.kwargs["session_key"] for c in calls[:3]}, {f"megaup:{ID}"})
        self.assertFalse(calls[2].kwargs["allow_redirects"])
        self.assertNotIn("Range", item.headers)

    def waits(self) -> list[int]:
        return [call.args[2] for call in self.arm.call_args_list]

    def test_a_short_wait_is_tried_first(self):
        self.run_with(reply(FILE_PAGE), reply(LINK_PAGE), reply("", 302, Location=CDN), file_reply(), secrets=CLEARED)
        self.assertEqual((self.waits(), self.wait_for_sync.call_count), ([3], 1))

    def test_a_refusal_waits_as_long_as_the_page_says(self):
        item, = self.run_with(reply(FILE_PAGE), reply(LINK_PAGE), reply(FILE_PAGE), reply("", 302, Location=CDN), file_reply(),
                              secrets=CLEARED)
        self.assertEqual((item.direct_url, self.waits()), (CDN, [3, 6]))

    def test_the_check_is_left_to_the_package_coordinator(self):
        with self.assertRaises(NeedsCaptcha) as caught:
            self.run_with(reply(FILE_PAGE), challenge())
        self.assertEqual((caught.exception.captcha_type, caught.exception.params["page_url"]), ("browser_session", CHECK))
        self.assertNotIn("site_key", caught.exception.params)

    def test_a_check_that_comes_back_after_an_answer_does_not_loop(self):
        with self.assertRaises(NeedsUser) as caught:
            self.run_with(reply(FILE_PAGE), challenge(), secrets={**CLEARED, "captcha_solution": {"token": "c"}})
        self.assertEqual(caught.exception.action, "browser_handoff")

    def test_a_link_for_another_file_is_not_used(self):
        with self.assertRaises(NeedsUser):
            self.run_with(reply(FILE_PAGE), reply(LINK_PAGE.replace(ID, "b" * 32)), secrets=CLEARED)

    def test_a_page_is_never_taken_for_the_file(self):
        def back() -> HttpResponseAdapter:
            return reply(FILE_PAGE, 200, content_type="text/html")
        disguised = reply("<!DOCTYPE html><title>Busy</title>", 200, content_type="application/octet-stream")
        for tail in ([back(), back()], [reply("", 302, Location=URL), back()], [reply("", 302, Location=CDN), back()],
                     [reply("", 302, Location=CDN), disguised]):
            with self.subTest(tail=tail), self.assertRaises(ProviderMappedError) as caught:
                self.run_with(reply(FILE_PAGE), reply(LINK_PAGE), *tail, secrets=CLEARED)
            self.assertEqual(caught.exception.category, "transient_network")

    def test_a_deleted_file_says_so(self):
        for gone in (reply("", 404), reply("<title>Error - MegaUp</title>File Not Found")):
            with self.subTest(gone=gone.status), self.assertRaises(ProviderMappedError) as caught:
                self.run_with(gone)
            self.assertEqual(caught.exception.category, "not_found")

    def test_listing_reads_only_the_file_page(self):
        item, = self.run_with(reply(FILE_PAGE), call=megaup.enumerate)
        self.assertEqual((item.display_name, item.size, item.direct_url, item.source_url),
                         ("Example.part2.rar", int(1.5 * 1024**3), None, URL))

    def test_the_browser_solver_reports_the_browser_it_used(self):
        import asyncio
        result = {"success": True, "cookies": {"cf_clearance": "c"}, "user_agent": "Browser/1"}
        with patch("engine.browser_solver.solver_daemon.solve_challenge_sync", return_value=result):
            answer = asyncio.run(AutomatedBrowserSolver().solve(CaptchaChallenge(
                captcha_type=CaptchaType.BROWSER_SESSION, params={"page_url": CHECK})))
        self.assertEqual(answer["user_agent"], "Browser/1")


if __name__ == "__main__":
    unittest.main()

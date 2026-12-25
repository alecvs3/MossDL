"""A plugin that meets a Cloudflare check reports a check; a refusal and a site that is down stay what they are."""
import json
import unittest
from pathlib import Path
from unittest import mock

from engine import http_client
from engine.errors import NeedsCaptcha, ProviderMappedError
from engine.http_client import HttpResponseAdapter
from engine.providers.cyberdrop_hosts import BuzzHeavierProvider, _post
from engine.providers.hosted import PixeldrainProvider, _fetch
from engine.reliability import FailureClass, RetryPolicy, decide_retry

CASES = {c["id"]: c for c in json.loads((Path(__file__).resolve().parents[1] / "fixtures" / "challenges" /
                                         "responses-v1.json").read_text(encoding="utf-8"))["cases"]}
CHECK = CASES["cf-interstitial"]["body"]
URL = "https://buzzheavier.com/f/abc123def456"
BUTTON = '<a class="download-btn" hx-get="/f/abc123def456/download?t=1">Download</a>'


def answer(status, body="", url=URL, **headers):
    return HttpResponseAdapter(body.encode(), status, url, {"content-type": "text/html", **{k.replace("_", "-"): v for k, v in headers.items()}})


class SharedHelpers(unittest.TestCase):
    def both(self, response):
        for method, call in (("get", _fetch), ("post", _post)):
            with self.subTest(method), mock.patch.object(http_client, method, side_effect=lambda *a, **k: response()):
                try:
                    call(URL)
                except Exception as exc:
                    yield exc
                else:
                    self.fail("no error")

    def test_a_check_is_reported_as_a_check(self):
        for status in (401, 403, 429, 503):
            for response in (lambda: answer(status, CHECK), lambda: answer(status, "", cf_mitigated="challenge")):
                for exc in self.both(response):
                    self.assertIsInstance(exc, NeedsCaptcha)
                    self.assertEqual((exc.captcha_type, exc.params["page_url"]), ("browser_session", URL))

    def test_a_real_refusal_is_still_a_refusal(self):
        blocked = "<title>Attention Required! | Cloudflare</title><h1>Sorry, you have been blocked</h1>"
        for status, body in ((401, "Sign in"), (403, "Forbidden"), (403, blocked)):
            for exc in self.both(lambda: answer(status, body, server="cloudflare")):
                self.assertIsInstance(exc, ProviderMappedError)
                self.assertEqual(exc.category, "authentication_required")

    def test_a_site_that_is_down_says_so_and_is_tried_again_at_growing_pauses(self):
        for status in (521, 522, 523):
            for exc in self.both(lambda: answer(status, "error")):
                self.assertIn("buzzheavier.com is down", str(exc))
                pauses = [decide_retry(exc, n, RetryPolicy(jitter_ratio=0), status) for n in range(5)]
                self.assertEqual([p.failure for p in pauses[:4]], [FailureClass.TRANSIENT_NETWORK] * 4)
                self.assertEqual([p.delay_seconds for p in pauses[:4]], [15.0, 30.0, 60.0, 60.0])
                self.assertFalse(pauses[4].retry)
        self.assertEqual(decide_retry("HTTP 503", 0, RetryPolicy(jitter_ratio=0)).delay_seconds, 1.0)

    def test_a_check_is_not_swallowed_on_the_way(self):
        with mock.patch.object(http_client, "get", return_value=answer(403, CHECK)):
            with self.assertRaises(NeedsCaptcha):
                PixeldrainProvider.resolve("https://pixeldrain.com/u/abc12345")


class BuzzHeavier(unittest.TestCase):
    PASSED = {"cf_clearance": "pass", "user_agent": "Browser/1"}

    def resolve(self, *answers):
        with mock.patch.object(http_client, "get", side_effect=answers) as get:
            try:
                return BuzzHeavierProvider.resolve(URL, self.PASSED)[0], get.call_args_list
            except Exception as exc:
                return exc, get.call_args_list

    def test_the_passed_check_goes_along_to_the_link_and_a_file_on_the_same_site_only(self):
        for target, kept in (("https://dl.buzzheavier.com/a.zip", True), ("https://cdn.example/a.zip", False)):
            item, calls = self.resolve(answer(200, BUTTON), answer(204, hx_redirect=target))
            self.assertEqual((item.direct_url, item.display_name), (target, "a.zip"))
            for call in calls:
                sent = call.kwargs["headers"]
                self.assertEqual((sent["User-Agent"], sent["Cookie"]), ("Browser/1", "cf_clearance=pass"))
            self.assertEqual("Cookie" in item.headers, kept)

    def test_a_check_on_the_button_is_reported_too(self):
        self.assertIsInstance(self.resolve(answer(200, BUTTON), answer(403, CHECK))[0], NeedsCaptcha)


if __name__ == "__main__":
    unittest.main()

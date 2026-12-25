"""Gateway pages that lead on through a second form or a scripted redirect (trimmed copies of saved pages)."""
from __future__ import annotations

import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from engine.continue_form import continue_form, scripted_target
from engine.dom_cleaner import DomCleaner
from engine.shortlink_resolver import RecursiveShortlinkResolver

HOME = "https://get.coreradio.online/"
FIRST = {"_method": "POST", "csrftoken": "YUhSMGNI", "continue": "continue"}
SECOND = """<body class="captcha-page"><nav><button type="button">Menu</button><a href="https://coreradio.online/forum">Login</a></nav>
<h4>See the ad and get the file</h4><form method="POST"><input type="hidden" name="csrftoken" value="YUhSMGNI">
<input type="hidden" name="step" value="2"><button type="submit" class="btn get-link">Get Link</button></form></body>"""
QUICK = "https://ouo.io/qs/RfFOqTB9?s=https://meganz.fun/l/c6b2"
MOVING_ON = """<html><head><script src="blob:https://mega.nz/91c4"></script><script>google_tag = 'aHR0cHM6Ly9zLmNvcmVyYWRpby5vbmxpbmUvcGN5dlpLcw=='</script>
</head><body><script src="/index2.js"></script><div class="loading-cloud"></div></body></html>"""


class FollowsForms(unittest.TestCase):
    def post(self, *answers, **options):
        """The user's click on the first form. Each answer is (status, headers, body, url)."""
        resolver = RecursiveShortlinkResolver()
        replies = [(status, "text/html", headers, body, url) for status, headers, body, url in answers]
        self.fetch = AsyncMock(side_effect=replies)
        with patch.object(resolver, "_fetch", self.fetch), patch("asyncio.sleep", AsyncMock()) as self.sleep:
            return asyncio.run(resolver.resolve_chain(HOME, method="POST", form_data=FIRST, **options))

    def test_the_whole_way_to_the_file(self):
        file = "https://files.example/Album_FLAC.tar"
        final, hops = self.post(
            (200, {}, SECOND, HOME), (302, {"location": QUICK}, "", HOME), (200, {}, MOVING_ON, "https://meganz.fun/l/c6b2"),
            (302, {"location": file}, "", "https://s.coreradio.online/pcyvZKs"))
        self.assertEqual(final, file)
        self.assertEqual([h.strategy for h in hops],
                         ["form_step", "safelink_post_extract", "param_extract", "scripted_redirect", "http_redirect"])
        second = self.fetch.await_args_list[1]
        self.assertEqual(second.kwargs, {"method": "POST", "post_data": {"csrftoken": "YUhSMGNI", "step": "2"}, "referer": HOME})

    def test_the_next_form_waits_as_long_as_its_page_says(self):
        self.post((200, {}, SECOND + '<div data-timer="25"></div>', HOME), (302, {"location": "https://pixeldrain.com/u/x"}, "", HOME))
        self.sleep.assert_awaited_once_with(25)

    def test_a_check_is_left_to_the_user(self):
        for allowed in (True, False):
            _, hops = self.post((200, {}, SECOND + '<div class="h-captcha" data-sitekey="k"></div>', HOME), allow_captcha=allowed)
            self.assertEqual((hops[-1].strategy, hops[-1].status, self.fetch.await_count), ("captcha_failed", "aborted", 1))

    def test_a_form_that_returns_itself_ends(self):
        final, hops = self.post(*[(200, {}, SECOND, HOME)] * 3)
        self.assertEqual((hops[-1].status, self.fetch.await_count), ("loop_detected", 2))

    def test_a_page_leading_nowhere_still_says_so(self):
        _, hops = self.post((200, {}, "<p>Nothing here</p>", HOME))
        self.assertIn("did not return a host link", hops[-1].error)


class ReadsForms(unittest.TestCase):
    PAGE = "https://gate.example/go?hash=abc#top"

    def form(self, inner: str, attributes: str = 'method="post"', button: str = "<button>Continue</button>"):
        return continue_form(f'<form {attributes}><input type="hidden" name="t" value="1">{inner}{button}</form>', self.PAGE)

    def test_the_address_is_the_pages_own_unless_the_form_names_one(self):
        own = "https://gate.example/go?hash=abc"
        self.assertEqual(self.form(""), (own, {"t": "1"}))
        self.assertEqual(self.form("", 'method="POST" action=""')[0], own)
        self.assertEqual(self.form("", 'method="POST" action="step2"')[0], "https://gate.example/step2")
        self.assertEqual(self.form("", button='<input type="submit" name="go" value="Get link">')[1], {"t": "1", "go": "Get link"})

    def test_explore_sends_the_first_form_to_the_full_address_too(self):
        cleaner = DomCleaner(self.PAGE)
        cleaner.feed('<form method="POST"><input type="hidden" name="t" value="1"><button type="submit">Click here to continue</button></form>')
        self.assertIn("https://gate.example/go?hash=abc", [e.target_url.split("#")[0] for e in cleaner.elements if e.method == "POST"])

    def test_forms_for_a_person_or_another_purpose_are_left_alone(self):
        self.assertIsNone(self.form('<input name="email">'))
        self.assertIsNone(self.form('<input type="password" name="p">'))
        self.assertIsNone(self.form("", 'action="/x"'))  # GET
        self.assertIsNone(self.form("", 'method="post" action="https://other.example/x"'))
        self.assertIsNone(self.form("", 'method="post" action="/logout"'))
        self.assertIsNone(self.form("", button="<button>Buy premium to continue</button>"))
        self.assertIsNone(self.form("", button="<button>Like</button>"))

    def test_two_possible_forms_are_not_guessed_between(self):
        one = '<form method="post"><input type="hidden" name="a" value="{}"><button>Download</button></form>'
        self.assertIsNone(continue_form(one.format(1) + one.format(2), self.PAGE))


class ReadsScripts(unittest.TestCase):
    def test_only_a_page_with_nothing_else_on_it(self):
        self.assertEqual(scripted_target(MOVING_ON), "https://s.coreradio.online/pcyvZKs")
        self.assertIsNone(scripted_target(MOVING_ON + '<a href="/x">Home</a>'))
        self.assertIsNone(scripted_target(MOVING_ON + "<script>b='aHR0cHM6Ly9vdGhlci5leGFtcGxlL3g='</script>"))
        self.assertIsNone(scripted_target("<script>x='aHR0cHM6L////////'</script>"))

    def test_a_plain_s_parameter_is_read_only_on_a_known_shortener(self):
        resolver = RecursiveShortlinkResolver()
        self.assertEqual(resolver._extract_embedded_param_url(QUICK), "https://meganz.fun/l/c6b2")
        self.assertIsNone(resolver._extract_embedded_param_url("https://site.example/find?s=https://meganz.fun/l/c6b2"))


if __name__ == "__main__":
    unittest.main()

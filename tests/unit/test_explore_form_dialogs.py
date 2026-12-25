"""A file name whose script opens a form is no direct file."""
import unittest

from engine.dom_cleaner import DomCleaner
from engine.element_scorer import ElementScorer
from engine.explore_form_dialogs import DRIVE_KEY, hold_back_form_dialogs
from engine.reliability import RetryPolicy, attempts_for, decide_retry

URL = "https://drive.site.test/Some%20Game"
FIELD = '<label for="apiKey">API Key</label><input type="text" id="apiKey" placeholder="Your API Key" name="api_key" required>'
GOOGLE = '<a href="https://accounts.google.com/o/oauth2/auth?client_id=x&amp;response_type=code&amp;scope=https%3A%2F%2Fwww.googleapis.com%2Fauth%2Fdrive">Get Key</a>'


def page(field=FIELD, link=GOOGLE, script="openDownloadModal(event, 'https://drive.site.test/download/abc/1');", dialog_id="downloadModal"):
    return f"""<html><head><title>Some Game</title></head><body><main><ul><li><a href="#" onclick="{script}">Some.Game.Build.1.rar</a></li>
<li><a href="https://drive.site.test/files/Some.Game.Fix.rar">Some.Game.Fix.rar</a></li></ul>
<div class="modal fade" id="{dialog_id}" role="dialog" aria-hidden="true"><div class="modal-dialog"><h5>Download</h5>
<form class="download-form">{field}</form>{link}<button type="button" onclick="handleDownloadButton()">Download</button></div></div></main></body></html>"""


def explore(html):
    cleaner = DomCleaner(URL)
    cleaner.feed(html)
    items = ElementScorer.score_all(cleaner.elements, source_url=URL)
    held = hold_back_form_dialogs(html, cleaner.elements, items)
    return held, {item.text: item for item in items}


class FormDialogTests(unittest.TestCase):
    def test_a_drive_key_dialog_is_named_and_offers_no_address(self):
        held, items = explore(page())
        item = items["Some.Game.Build.1.rar"]
        self.assertEqual((held, item.tag, item.target_url, item.followable, item.unfollowable_reason), (1, "button", "", False, DRIVE_KEY))
        self.assertNotEqual(items["Some.Game.Fix.rar"].target_url, "")
        self.assertTrue(items["Some.Game.Fix.rar"].followable)
        self.assertEqual(items["Download"].category, "secondary")

    def test_another_required_field_gets_the_general_sentence(self):
        for link in ("", '<a href="https://accounts.google.com/o/oauth2/auth?scope=openid%20email">Sign in with Google</a>'):
            reason = explore(page(link=link))[1]["Some.Game.Build.1.rar"].unfollowable_reason
            self.assertIn("API Key", reason)
            self.assertNotIn("Drive", reason)

    def test_a_dialog_that_asks_for_nothing_changes_nothing(self):
        for field in ("", '<input type="hidden" name="t" value="1" required>', '<input type="text" name="note">'):
            held, items = explore(page(field=field))
            self.assertEqual((held, items["Some.Game.Build.1.rar"].target_url), (0, "https://drive.site.test/download/abc/1"))

    def test_a_script_that_opens_no_dialog_changes_nothing(self):
        self.assertEqual(explore(page(script="count('https://drive.site.test/download/abc/1')"))[0], 0)


class RefusedAddressTests(unittest.TestCase):
    def tries(self, status, saved=0):
        policy, error = RetryPolicy(max_attempts=attempts_for(status, 4, saved)), RuntimeError(f"HTTP {status} refused")
        return next(n for n in range(9) if not decide_retry(error, n, policy, status).retry)

    def test_a_refused_file_address_gets_one_fresh_try(self):
        self.assertEqual((self.tries(401), self.tries(403)), (1, 1))

    def test_an_address_that_ran_out_midway_and_other_faults_keep_every_try(self):
        self.assertEqual((self.tries(403, saved=5_000_000), self.tries(503)), (4, 4))


if __name__ == "__main__":
    unittest.main()

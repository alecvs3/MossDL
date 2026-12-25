"""Dialogs that open after Download is pressed, and checks that do not guard the page they sit on."""
import asyncio
import inspect
import unittest

from engine import rust_session
from engine.explore_orchestrator import _evaluate_page_gate, _parse_html
from engine.page_dialog import refusal, refusal_message, wait_for_dialog
from engine.page_state_detector import analyze_page_state
from tests.unit.test_late_content import Looks

PAUSED = "Download\n1fichier requests are temporarily paused. Please try again later.\nRetry available in 372 s.\nTry again"


def dialog(text, link=False):
    return {"dialog_text": text, "has_link": link}


class DialogTests(unittest.TestCase):
    def wait(self, *states, **options):
        page = Looks(*states)
        return asyncio.run(wait_for_dialog(page, poll=0.01, **options)), page.looked

    def test_waits_for_the_link_a_dialog_is_preparing(self):
        busy = dialog("Download\nSecurity verification in progress...\nVerifying...")
        self.assertEqual(self.wait(busy, dialog("Preparing download..."), dialog("Open 1fichier", True)), (None, 3))

    def test_reports_a_refusal_at_once_with_the_sites_wait(self):
        result, looked = self.wait(dialog("Preparing download..."), dialog(PAUSED))
        self.assertEqual((result[1], looked), (372, 2))
        message = refusal_message(*result)
        self.assertIn("temporarily paused", message)
        self.assertIn("about 7 minutes", message)

    def test_a_dialog_with_a_link_is_never_a_refusal(self):
        self.assertEqual(self.wait(dialog("If it fails, try again later", True)), (None, 1))

    def test_no_dialog_or_an_idle_one_costs_one_look(self):
        for state in (dialog(""), dialog("Choose a mirror"), [], RuntimeError("context destroyed")):
            self.assertEqual(self.wait(state), (None, 1))

    def test_gives_up_on_a_dialog_that_never_finishes(self):
        result, looked = self.wait(dialog("Loading"), max_wait=0.05)
        self.assertIsNone(result)
        self.assertGreater(looked, 1)

    def test_refusal_units(self):
        self.assertEqual(refusal("Too many requests. Try again in 2 hours")[1], 7200)
        self.assertEqual(refusal("Daily limit reached"), ("Daily limit reached", None))
        self.assertIsNone(refusal("Your file is ready in 5 seconds"))


class GateTests(unittest.TestCase):
    URL = "https://books.test/work/1/download/"
    WIDGET = '<div class="cf-turnstile" data-sitekey="x"><input type="hidden" name="cf-turnstile-response"></div>'
    LINKS = "".join(f'<a href="/download_ebook/{n}/">pdf {n}</a>' for n in range(4))

    def gate(self, body):
        html = f"<html><head><title>Downloads</title></head><body>{body}</body></html>"
        cleaner = _parse_html(html, self.URL)
        report = analyze_page_state(200, {}, html, cleaner)
        gate, _ = _evaluate_page_gate(cleaner, html, self.URL, 200, used_headless=True, static_signals=[])
        return report.captcha_detected, gate

    def test_a_check_on_the_search_box_does_not_gate_the_page(self):
        form = f'<form action="/search/" method="get"><input type="text" name="q">{self.WIDGET}</form>'
        self.assertEqual(self.gate(form + self.LINKS), (False, None))

    def test_a_check_on_the_download_form_still_does(self):
        self.assertEqual(self.gate(f'<form action="/get" method="post">{self.WIDGET}<button>Continue</button></form>'),
                         (True, "captcha_gate"))

    def test_cutcaptcha_has_to_be_a_widget_and_not_a_name(self):
        self.assertFalse(self.gate('<a href="https://github.com/x/cutcaptcha">x/cutcaptcha</a>' + self.LINKS)[0])
        self.assertTrue(self.gate('<div class="cutcaptcha"></div>')[0])
        self.assertTrue(self.gate('<input name="cutcaptcha-response">')[0])


class HlsTests(unittest.TestCase):
    def test_a_transfer_without_a_known_size_can_be_waited_for(self):
        self.assertIsNone(inspect.signature(rust_session.wait_for_result).parameters["on_total"].default)

"""Regression coverage for site access and anonymous handoff evidence."""
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from benchmark.explore_corpus.audit_captchas import audit as audit_captchas
from benchmark.explore_corpus.audit_handoffs import audit, probe_item
from engine.errors import NeedsUser, ProviderUnavailable
from engine.explore_orchestrator import detect_access_gate, orchestrate_explore
from engine.explore_session import is_locker_navigation
from engine.page_state_detector import login_required
from engine.providers.mod_lockers import ModsfireProvider, ShareModsProvider, _detect_captcha_or_waf


class AccessTests(unittest.TestCase):
    def test_sign_in_and_second_factor(self):
        for html in ('<h1>Log in</h1><input autocomplete="username">',
                     '<title>Verify your identity</title><input autocomplete="one-time-code">',
                     '<main>Sign in to continue</main>'):
            self.assertEqual(detect_access_gate("", html, element_count=6)[0], "login_gate")
        self.assertTrue(login_required('<input type=password>', 'https://example.org/login'))

    def test_optional_accounts(self):
        for html in ('<script>Sign in to continue</script>', '<nav>Log in to continue</nav>',
                     '<dialog><h2>Sign in</h2><input type=password></dialog>',
                     '<h2>Sign in</h2><input type=password autocomplete=new-password>',
                     '<h1>File password</h1><input type=password>',
                     '<h1>Log in</h1><input type=email disabled>'):
            self.assertFalse(login_required(html), html)

    def test_waiting_page_is_not_a_captcha_prompt(self):
        self.assertEqual(detect_access_gate("Just a moment...", "")[0], "verification_gate")
        self.assertEqual(detect_access_gate("Just a moment...", "Verify you are human")[0], "captcha_gate")
        self.assertIsNone(detect_access_gate("Downloads", "<p>Just a moment...</p>")[0])

    @patch("benchmark.explore_corpus.audit_captchas.run_live_suite")
    def test_audit_only_replays_corpus_ids(self, run):
        row = {"id": "a", "split": "train", "gate_type": "captcha_gate", "hop_trace": ["bf:captcha"]}
        with self.assertRaises(ValueError):
            audit_captchas({"outcomes": [row, {"split": "frozen_holdout"}]})
        self.assertEqual(audit_captchas({"outcomes": [dict(row, gate_type="login_gate")]}), [])
        run.assert_not_called()
        run.return_value = {"outcomes": [dict(row, domain="source.example", status="bucket_d_gate",
            gate_host="mirror.example", gate_evidence="frame_with_area", url="https://source.example/?secret")]}
        result = audit_captchas({"outcomes": [row]})
        self.assertEqual(run.call_args.kwargs["site_ids"], {"a"})
        self.assertEqual(result[0]["gate_host"], "mirror.example")
        self.assertNotIn("secret", str(result))

    def test_challenge_evidence(self):
        passive = '<style>.cf-turnstile{}</style><script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script>'
        for body, expected in ((passive, False), ('<div class="cf-turnstile"></div>', True)):
            self.assertEqual(bool(_detect_captcha_or_waf(body, 200, "https://example.org", "site")), expected)
            self.assertEqual(bool(detect_access_gate("", body)[0]), expected)

    def test_provider_countdown(self):
        plugins = MagicMock()
        plugins.provider_for.return_value = "sharemods"
        plugins.resolve.side_effect = NeedsUser("wait", "browser_handoff", {"reason": "countdown_gate"})
        result = orchestrate_explore("https://sharemods.com/abc123", plugins=plugins)
        self.assertEqual(result["gate_type"], "countdown_gate")
        self.assertFalse(result["elements"])

    def test_locker_navigation(self):
        for path in ("/make_money/", "/pages/download/", "/authors/name", "/"):
            self.assertTrue(is_locker_navigation("https://sharemods.com" + path))
        self.assertFalse(is_locker_navigation("https://sharemods.com/ab123/mod.zip.html"))
        self.assertFalse(is_locker_navigation("https://example.org/pages/download/"))
        self.assertFalse(is_locker_navigation("https://modsfire.com/guide12345"))

    def test_download_forms(self):
        pick = ShareModsProvider._pick_download_form
        base = "https://sharemods.com/abc123"
        self.assertIsNone(pick('<form method=post><input name=username></form>', base))
        for extra in ('<input type=password>', ''):
            action = "" if extra else "https://other.example/"
            with self.assertRaises(ProviderUnavailable):
                pick(f'<form method=post action="{action}"><input name=op value=download1>{extra}</form>', base)

    @patch("engine.providers.mod_lockers._probe_direct_file")
    @patch("engine.providers.mod_lockers._http_get_html")
    def test_generation(self, fetch, probe):
        base = "https://modsfire.com/AbCd1234"
        step = "https://modsfire.com/download/AbCd1234/token"
        first = (f'<a class="download-button" href="{step}">Generate</a>', base, {})
        fetch.side_effect = [first, ('<a href="/d/AbCd1234">Download</a>', step, {})]
        probe.return_value = ("https://cdn.example.org/file.zip", "file.zip", 10)
        self.assertEqual(ModsfireProvider.resolve(base)[0].direct_url, probe.return_value[0])
        self.assertEqual(probe.call_args.args[:2], ("https://modsfire.com/d/AbCd1234", step))
        fetch.side_effect = [first, ('<a href="/d/Other">Download</a>', step, {})]
        with self.assertRaises(ProviderUnavailable):
            ModsfireProvider.resolve(base)
        probe.assert_called_once()

    @patch("benchmark.explore_corpus.audit_handoffs.http_client.request")
    def test_probe(self, request):
        item = SimpleNamespace(direct_url="https://example.org/file?token=private", headers={}, cookies={}, postprocess=None)
        response = request.return_value.__enter__.return_value
        response.headers = {}
        for code, prefix, expected in ((206, b"PK\x03\x04", "file_bytes"), (200, b"<html>", "non_file_response"),
                                       (403, b"Denied", "access_denied"), (302, b"", "redirect_unchecked")):
            response.status = code
            response.read.return_value = prefix
            result = probe_item(item)
            self.assertEqual(result["status"], expected)
            self.assertNotIn("private", str(result))
        response.read.assert_called_with(512)
        self.assertFalse(request.call_args.kwargs["allow_redirects"])

    def test_holdout_excluded(self):
        with self.assertRaises(ValueError):
            audit({"outcomes": [{"split": "frozen_holdout"}]})

"""Unit tests for visible-text-only archive password hint extraction."""
from __future__ import annotations

import unittest

from engine.password_hints import extract_password_hints, normalize_source_origin


class PasswordHintsTests(unittest.TestCase):
    def test_skips_hidden_script_style_and_comments(self) -> None:
        html = """
        <html><head><title>Password: head-secret</title></head><body>
          <!-- Password: comment-secret -->
          <script>const p = "Password: script-secret";</script>
          <style>.x::after { content: "Password: style-secret"; }</style>
          <noscript>Password: noscript-secret</noscript>
          <div hidden>Password: hidden-attr</div>
          <div aria-hidden="true">Password: aria-hidden</div>
          <div style="display: none">Password: display-none</div>
          <div style="visibility:hidden">Password: vis-hidden</div>
          <div style="opacity:0">Password: zero-opacity</div>
          <p>Password: visible-site.org</p>
        </body></html>
        """
        self.assertEqual(extract_password_hints(html), ["visible-site.org"])

    def test_multilingual_labels_and_domain_passwords(self) -> None:
        html = """
        <p>Contraseña: es-pass.example</p>
        <p>Senha: pt-pass</p>
        <p>Mot de passe : fr-pass</p>
        <p>Passwort: de-pass</p>
        <p>Пароль: ru-pass</p>
        <p>解压密码：zh-pass</p>
        <p>パスワード: jp-pass</p>
        <p>비밀번호: ko-pass</p>
        """
        hints = extract_password_hints(html, max_candidates=10)
        for expected in ("es-pass.example", "pt-pass", "fr-pass", "de-pass", "ru-pass", "zh-pass", "jp-pass", "ko-pass"):
            self.assertIn(expected, hints)

    def test_rejects_placeholders_prose_dedupes_and_caps(self) -> None:
        html = """
        <p>Password: None</p>
        <p>Password: N/A</p>
        <p>Password: free</p>
        <p>Password: a very long sentence with way too many words inside it</p>
        <p>Password: https://evil.test/x?token=abc</p>
        <p>PW: first</p>
        <p>Pass: first</p>
        <p>PW: second</p>
        <p>PW: third</p>
        <p>PW: fourth</p>
        <p>PW: fifth</p>
        <p>PW: sixth</p>
        <p>PW: """ + ("x" * 140) + """</p>
        """
        hints = extract_password_hints(html)
        self.assertEqual(hints, ["first", "second", "third", "fourth", "fifth"])

    def test_normalize_source_origin(self) -> None:
        self.assertEqual(normalize_source_origin("https://Example.ORG:443/post/1?a=b#c"), "https://example.org")
        self.assertEqual(normalize_source_origin("http://site.test:80/file"), "http://site.test")
        self.assertEqual(normalize_source_origin("https://site.test:8443/file"), "https://site.test:8443")
        self.assertIsNone(normalize_source_origin("ftp://site.test/file"))
        self.assertIsNone(normalize_source_origin("javascript:alert(1)"))
        self.assertIsNone(normalize_source_origin(None))


if __name__ == "__main__":
    unittest.main()

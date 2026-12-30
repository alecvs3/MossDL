"""Unit parity tests for the Turbobit / trbt.cc / Hitfile provider."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from engine.errors import NeedsUser, ProviderMappedError
from engine.providers import turbobit


class _FakeResp:
    def __init__(self, text: str, status: int = 200, url: str = "https://turbobit.net/abc123def456.html") -> None:
        self._data = text.encode("utf-8")
        self.status = status
        self.url = url
        self.headers = {"Content-Type": "text/html; charset=utf-8"}

    def read(self, _limit: int = -1) -> bytes:
        return self._data


class TurbobitParityTests(unittest.TestCase):
    def test_canonical_host_and_file_id_normalization(self) -> None:
        self.assertEqual(turbobit._canonical_host("https://trbt.cc/abc123def456.html"), "turbobit.net")
        self.assertEqual(turbobit._canonical_host("https://tbit.to/abc123def456.html"), "turbobit.net")
        self.assertEqual(turbobit._canonical_host("https://hil.to/abc123def456.html"), "hitfile.net")
        self.assertEqual(turbobit._file_id("https://turbobit.net/download/free/abc123def456"), "abc123def456")
        self.assertEqual(turbobit._page_url("https://trbt.cc/abc123def456.html"), "https://turbobit.net/abc123def456.html")
        self.assertEqual(
            turbobit._free_page_url("https://trbt.cc/abc123def456.html"),
            "https://turbobit.net/download/free/abc123def456",
        )

    def test_metadata_extraction(self) -> None:
        html_doc = '<h1 class="file-title">archive_part1.rar</h1><span class="file-size">128.5 MB</span>'
        name, size = turbobit._name_and_size(html_doc, "https://turbobit.net/abc123def456.html")
        self.assertEqual(name, "archive_part1.rar")
        self.assertIsNotNone(size)
        self.assertGreater(size or 0, 100_000_000)

    def test_deleted_file_maps_to_not_found(self) -> None:
        gone_html = "<html><body>File was not found. It could possibly be deleted.</body></html>"
        with patch.object(turbobit.http_client, "request", return_value=_FakeResp(gone_html)):
            with self.assertRaises(ProviderMappedError) as ctx:
                turbobit.resolve("https://turbobit.net/abc123def456.html")
            self.assertIn("not found", str(ctx.exception).lower())

    def test_free_page_turnstile_requests_user_or_captcha(self) -> None:
        page_html = (
            '<html><h1 class="file-title">demo.zip</h1><span class="file-size">12 MB</span>'
            '<div class="cf-turnstile" data-sitekey="0x4AAAAAAA_demo"></div></html>'
        )
        with patch.object(turbobit.http_client, "request", return_value=_FakeResp(page_html)):
            with self.assertRaises(NeedsUser) as ctx:
                turbobit.resolve("https://turbobit.net/abc123def456.html")
            self.assertIn("turnstile", str(ctx.exception).lower())


if __name__ == "__main__":
    unittest.main()

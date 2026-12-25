"""Phase 4 unit tests: XFileSharing template base, turbobit plugin, and Explore outcome scorecard."""
from __future__ import annotations

import pathlib
import unittest
from unittest import mock

from engine.errors import NeedsUser, ProviderMappedError
from engine.providers import ddownload, turbobit
from engine.providers.xfs_template import detect_xfs_page, parse_xfs_form, xfs_is_gone
from scripts.dev_logs import render_explore_scorecard


_XFS_HTML = """
<html><body>
<form name="F1" method="POST">
  <input type="hidden" name="op" value="download2">
  <input type="hidden" name="id" value="abc123456789">
  <input type="hidden" name="rand" value="rnd999">
  <span class="countdown">30</span>
  <div class="cf-turnstile" data-sitekey="0x4AAAAA_TEST_KEY"></div>
</form>
</body></html>
"""


class _FakeResp:
    def __init__(self, status: int, body: str, url: str = "") -> None:
        self.status = status
        self._body = body.encode("utf-8")
        self.url = url
        self.headers = {"Content-Type": "text/html"}

    def read(self, _n: int = -1) -> bytes:
        return self._body


class XfsTemplateTests(unittest.TestCase):
    def test_parse_and_detect_xfs_form(self) -> None:
        info = detect_xfs_page("https://unknown-xfs-host.example/abc123456789/file.rar", _XFS_HTML)
        self.assertIsNotNone(info)
        assert info is not None
        self.assertEqual(info.op, "download2")
        self.assertEqual(info.fields["rand"], "rnd999")
        self.assertEqual(info.turnstile_site_key, "0x4AAAAA_TEST_KEY")
        self.assertEqual(info.countdown_seconds, 30)
        self.assertFalse(xfs_is_gone(_XFS_HTML))
        self.assertTrue(xfs_is_gone("<html><body>File Not Found</body></html>"))

    def test_ddownload_reuses_xfs_template_parser(self) -> None:
        pending = ddownload._pending(_XFS_HTML, "https://ddownload.com/abc123456789/test.rar", {"sid": "1"})
        self.assertEqual(pending["site_key"], "0x4AAAAA_TEST_KEY")
        self.assertEqual(pending["fields"]["rand"], "rnd999")


class TurbobitProviderTests(unittest.TestCase):
    def test_enumerate_extracts_name_and_size_from_trbt_short_domain(self) -> None:
        html_body = '<html><span class="file-title">AlbumFLAC.rar</span><span class="file-size">481.2 MB</span></html>'
        with mock.patch("engine.http_client.request", return_value=_FakeResp(200, html_body, "https://turbobit.net/qg1i1ngrod6m.html")):
            items = turbobit.enumerate("https://trbt.cc/qg1i1ngrod6m.html")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].display_name, "AlbumFLAC.rar")
        self.assertGreater(items[0].size or 0, 400_000_000)

    def test_resolve_maps_404_and_quota_and_free_handoff(self) -> None:
        with mock.patch("engine.http_client.request", return_value=_FakeResp(200, "<html>File was not found</html>")):
            with self.assertRaises(ProviderMappedError) as cm:
                turbobit.resolve("https://trbt.cc/qg1i1ngrod6m.html")
        self.assertEqual(cm.exception.category, "not_found")

        quota_html = "<html>From your IP range the limit of connections has been reached. Please wait 45 minutes.</html>"
        with mock.patch("engine.http_client.request", return_value=_FakeResp(200, quota_html)):
            with self.assertRaises(ProviderMappedError) as cm2:
                turbobit.resolve("https://turbobit.net/qg1i1ngrod6m.html")
        self.assertEqual(cm2.exception.category, "quota")

        free_html = '<html><span class="file-title">AlbumFLAC.rar</span><a href="/download/free/qg1i1ngrod6m">Free</a></html>'
        with mock.patch("engine.http_client.request", return_value=_FakeResp(200, free_html, "https://turbobit.net/qg1i1ngrod6m.html")):
            with self.assertRaises(NeedsUser) as nu:
                turbobit.resolve("https://trbt.cc/qg1i1ngrod6m.html")
        self.assertEqual(nu.exception.action, "browser_handoff")
        self.assertEqual(nu.exception.challenge["url"], "https://turbobit.net/download/free/qg1i1ngrod6m")


class ScorecardTests(unittest.TestCase):
    def test_explore_scorecard_counts_funnel_and_invariants(self) -> None:
        events = [
            {"message": "[EXPLORE_RANKED] https://site.example/post: 10 elements"},
            {"message": "[FOLLOW_CAPTURE] https://cdn.example/file.zip"},
            {"message": "[t1] (complete) Download completed"},
            {"message": "[EXPLORE_OUTCOME] completed host=cdn.example provider=generic", "context": {"host": "cdn.example", "outcome": "completed"}},
            {"message": "[CLEARANCE_NOT_REUSED] ddownload.com: user_agent_mismatch"},
        ]
        out = render_explore_scorecard(events, {"session_id": "s-test"}, pathlib.Path("."))
        self.assertIn("explored=1, follow_captures=1, completed=1", out)
        self.assertIn("clearance_not_reused(ua_mismatch): 1", out)
        self.assertIn("cdn.example: completed=1, failed=0, quota=0", out)


if __name__ == "__main__":
    unittest.main()

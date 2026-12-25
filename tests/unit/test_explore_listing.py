"""Regression cases for handoffs that previously wandered into unrelated pages."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from engine.explore_listing import child_directory, installer_links
from engine.explore_orchestrator import _parse_html, orchestrate_explore, rank_page_links
from engine.shortlink_resolver import RecursiveShortlinkResolver


TABLE = """
<table><thead><tr><th>Product version</th><th>Mac OS X</th><th>Windows x86-64</th>
<th>Checksum for Windows</th></tr></thead>
<tr><td>19.0</td><td><a href="/getfile.jsp?fileid=1"><svg></svg></a></td>
<td><a href="/getfile.jsp?fileid=2"><svg></svg></a></td>
<td><a href="/getfile.jsp?fileid=3">Checksum</a></td></tr></table>
<a href="https://news.test/blog">Blog</a>
"""
SOURCE = "https://site.test/downloads/"


def rank(html):
    return rank_page_links(_parse_html(html, SOURCE), html, SOURCE, contextual=True)[0]


class ListingRoutes(unittest.TestCase):
    def test_directory_chooses_child_without_removing_siblings(self):
        items = rank('<title>Index of /downloads/</title><a href="../">..</a>'
                     '<a href="Aachen/">Aachen</a><a href="Berlin/">Berlin</a>')
        self.assertEqual([item.text for item in items[:2]], ["Aachen", "Berlin"])
        self.assertTrue(all(item.followable for item in items[:2]))
        for url in ("https://other.test/downloads/A/", SOURCE, SOURCE + "a/b/", SOURCE + "../"):
            self.assertFalse(child_directory(SOURCE, url))

    def test_regular_page_does_not_promote_arbitrary_directories(self):
        items = rank('<title>Site</title><a href="About/">About</a>')
        self.assertLess(items[0].score, 55)

    def test_native_platform_beats_other_installer_and_checksum(self):
        for system, target in [("windows", "2"), ("macos", "1")]:
            with patch("engine.explore_systems.this_computer", return_value=(system, "x86_64")):
                items = rank(TABLE)
                self.assertTrue(items[0].target_url.endswith("fileid=" + target))
                self.assertIn("19.0", items[0].text)
                self.assertLess(next(i.score for i in items if i.target_url.endswith("fileid=3")), 70)

    def test_ambiguous_platform_column_is_not_guessed(self):
        self.assertFalse(installer_links(TABLE.replace("<td>", '<td colspan="2">', 1), SOURCE))

    def test_installer_table_stops_generic_shortlink_scan(self):
        resolver = RecursiveShortlinkResolver()
        with patch.object(resolver, "_fetch", AsyncMock(return_value=(200, "text/html", {}, TABLE, SOURCE))):
            final, _ = asyncio.run(resolver.resolve_chain(SOURCE))
        self.assertEqual(final, SOURCE)


class RequestContext(unittest.TestCase):
    def test_same_origin_request_sends_the_page_address_without_its_fragment(self):
        with patch("engine.route_http.urlopen") as fetch:
            response = fetch.return_value.__enter__.return_value
            response.headers = {"Content-Type": "text/html"}
            response.read.return_value = b'<a href="/foo.zip">Download</a>'
            orchestrate_explore(SOURCE, source_url="https://site.test/path?key=1#test")
        self.assertEqual(fetch.call_args.args[0].get_header("Referer"), "https://site.test/path?key=1")

    def test_literal_post_target_requires_matching_host_name_and_file(self):
        extract = RecursiveShortlinkResolver()._extract_post_response_target
        def target(url):
            return extract(f'var DOWNLOAD_URL = "{url}"; var FILE_NAME = "demo.zip";', SOURCE)

        valid = "https://files.site.test/demo.zip"
        self.assertEqual(target(valid), valid)
        for url in ("https://site.test.evil.test/demo.zip", "https://files.site.test/ad.zip",
                    "https://unrelated.test/demo.zip", "https://site.test/demo.zip.js"):
            self.assertIsNone(target(url))

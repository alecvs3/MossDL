"""Another site's link is followed only when the page shows it is the way on; a file host's page is pressed."""
from __future__ import annotations

import asyncio
import unittest
from unittest import mock

from engine.continue_form import download_form
from engine.shortlink_resolver import RecursiveShortlinkResolver
from engine.telemetry import telemetry_bus
from engine.way_on import ways_on

FILE_PAGE = "https://files.example.test/abcdefgh1234/sample.zip"
GATE = "https://gate.example.test/g/1"
NEXT = "https://unknown.example.test/d/9"
FORM = """<form method="POST" action=""><input type="hidden" name="op" value="download1">
<input type="hidden" name="id" value="abcdefgh1234"><button type="submit" name="method_premium">Go Premium</button>
<button type="submit" name="method_free" value="Free Download">Continue</button></form>"""
FOOTER = """<footer><a href="https://blog.other.test/">Blog</a><a href="https://store.other.test/app">Get the app</a></footer>"""
MENU = "".join(f'<a href="/page{n}">Page {n}</a>' for n in range(20))


def resolve(pages: dict[str, str], start: str):
    resolver = RecursiveShortlinkResolver()
    resolver.http_fetcher = lambda url: (200, "text/html", {}, pages.get(url, "<p>end</p>"))
    with mock.patch.object(resolver.bypass_vip, "enabled", False):
        url, hops = asyncio.run(resolver.resolve_chain(start))
    return url, [hop.strategy for hop in hops]


class FileHostPageTests(unittest.TestCase):
    def test_download_form_is_pressed_through_and_footer_links_are_left(self):
        self.assertEqual(resolve({FILE_PAGE: FORM + FOOTER}, FILE_PAGE), (FILE_PAGE, ["page_needs_press"]))

    def test_other_forms_are_not_a_file_page(self):
        for page in ('<form method="post"><input type="hidden" name="op" value="login"><input type="submit" value="Log in"></form>',
                     FORM.replace('action=""', 'action="https://elsewhere.test/x"'), "<p>No form</p>"):
            self.assertFalse(download_form(page, FILE_PAGE), page)

    def test_a_file_page_without_its_form_keeps_its_address(self):
        url, steps = resolve({FILE_PAGE: "<h1>Gone</h1>" + FOOTER}, FILE_PAGE)
        self.assertEqual((url, steps), (FILE_PAGE, ["html_landing_page"]))


class WayOnTests(unittest.TestCase):
    def test_a_gateways_only_link_to_an_unknown_host_is_followed(self):
        for page in (f'<a href="{NEXT}">Continue</a>', f'<a href="{NEXT}"><img src="/go.png"></a>',
                     MENU + f'<a href="{NEXT}">Get Link</a>', f'<meta http-equiv="refresh" content="0; url={NEXT}">'):
            url, steps = resolve({GATE: page}, GATE)
            self.assertEqual((url, steps[:1]), (NEXT, ["html_extract"]), page)

    def test_an_articles_outbound_links_are_not_followed(self):
        article = MENU + '<p><a href="https://shop.other.test/item/4">a good chair</a></p>' + FOOTER
        self.assertEqual(resolve({GATE: article}, GATE), (GATE, []))

    def test_a_file_or_a_known_file_host_needs_no_download_label(self):
        for link in ("https://www.mediafire.com/file/abc123/x", "https://cdn.other.test/x/setup.zip"):
            url, _ = resolve({GATE: MENU + f'<a href="{link}">Mirror 1</a>'}, GATE)
            self.assertEqual(url, link)
        self.assertEqual(resolve({GATE: MENU + '<a href="https://www.mediafire.com/">Our host</a>'}, GATE), (GATE, []))

    def test_each_refusal_is_reported_with_its_reason(self):
        links = ["https://name.medium.com/", "https://play.google.com/store/apps/details?id=x",
                 "https://blog.other.test/", "https://store.other.test/app"]
        page = f'<a href="{links[0]}">Download</a><a href="{links[1]}">Download</a><a href="{links[2]}">Our blog</a>' \
               f'<nav><a href="{links[3]}">Download app</a></nav>'
        with mock.patch.object(telemetry_bus, "record") as record:
            self.assertEqual(ways_on(page, GATE, links), [])
        rejected = record.call_args.kwargs["context"]["rejected"]
        self.assertEqual([row["url"] for row in rejected], links)
        self.assertEqual(len({row["reason"] for row in rejected}), 3)


if __name__ == "__main__":
    unittest.main()

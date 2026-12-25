"""Release pages: the file host link named after the page beats the site's other releases; listings keep theirs.

The flacattack.net, coreradio.online and flacmusic.info pages are cut down from traces of 2026-12-23.
"""
from __future__ import annotations

import unittest

from engine import explore_orchestrator as explore
from engine.explore_format_links import is_format_label, is_gateway
from engine.explore_likely import star_likely
from tests.unit.test_explore_likely import link, says

SITE = "https://flacattack.net"
RELEASES = {
    166465: ("pyraxx-through-hell-2026-flac", "Pyraxx - Through Hell (2026) [FLAC]", "Pyraxx_-_Through_Hell-(DWRF118)-WEB-FLAC-2026.rar"),
    133082: ("pyraxx-jigsaw-edit-2025-flac", "Pyraxx - Jigsaw (Edit) (2025) [FLAC]", "Pyraxx_-_Jigsaw_(Edit)-(NMR121)-WEB-FLAC-2025.rar"),
    125467: ("pyraxx-demolition-2025-flac", "Pyraxx - Demolition (2025) [FLAC]", ""),
    166466: ("juized-dont-say-its-done-2026-flac", "Juized - Don't Say It's Done (2026) [FLAC] ››", ""),
}
HELL, JIGSAW = f"{SITE}/download/166465/{RELEASES[166465][0]}", f"{SITE}/download/133082/{RELEASES[133082][0]}"


def ranked(html: str, url: str):
    items, _ = explore.rank_page_links(explore._parse_html(html, url), html, url, contextual=True)
    return items


def shown(items) -> list[str]:
    return [item.target_url for item in items if item.category == "high_utility" and not item.is_chrome]


def page(title: str, body: str) -> str:
    return f"<html><head><title>{title}</title></head><body>{body}</body></html>"


def anchor(url: str, label: str) -> str:
    return f'<p><a href="{url}">{label}</a></p>'


def rapidgator(name: str) -> str:
    return f"https://rapidgator.net/file/88027fa340cc57a97aef713ebc03054c/{name}.html"


def others(own: int) -> str:
    return "".join(anchor(f"/download/{number}/{slug}", label) for number, (slug, label, _) in RELEASES.items() if number != own)


def release(own: int, links: str | None = None) -> str:
    _, label, name = RELEASES[own]
    links = anchor(rapidgator(name), name) if links is None else links
    return page(f"FLAC Attack {label} | Hardcore download", f"<h1>{label}</h1>{links}{others(own)}<a href='/artist/Pyraxx'>more of Pyraxx</a>")


class OwnFileTests(unittest.TestCase):
    def test_the_file_named_after_the_page_is_the_only_download(self) -> None:
        for number, url in ((166465, HELL), (133082, JIGSAW)):
            with self.subTest(url):
                items = ranked(release(number), url)
                self.assertEqual(shown(items), [rapidgator(RELEASES[number][2])])
                self.assertTrue(items[0].is_best)
                self.assertGreaterEqual(items[0].score, 90)

    def test_the_browser_check_before_the_page_offers_nothing(self) -> None:
        html = page("Just a moment...", '<h1>flacattack.net</h1><p>Performing security verification</p><a href="https://www.cloudflare.com/">Cloudflare</a>')
        self.assertEqual(shown(ranked(html, HELL)), [])

    def test_mirrors_of_the_file_stay_together(self) -> None:
        name = RELEASES[166465][2]
        links = (anchor(rapidgator(name), name) + anchor(f"https://nitroflare.com/view/ABC123/{name}", name)
                 + anchor("https://1fichier.com/?abc123", "Through_Hell-Pyraxx-WEB-FLAC-2026.rar"))
        items = ranked(release(166465, links), HELL)
        self.assertEqual({item.host for item in items[:3]}, {"rapidgator.net", "nitroflare.com", "1fichier.com"})
        self.assertEqual(len({item.score for item in items[:3]}), 1)
        self.assertEqual(len(shown(items)), 3)
        self.assertEqual(sum(item.is_best for item in items), 1)

    def test_a_host_link_without_a_name_still_shows_the_releases_are_not_downloads(self) -> None:
        items = ranked(release(166465, anchor("https://rapidgator.net/file/88027fa340cc57a97aef713ebc03054c", "Rapidgator")), HELL)
        self.assertEqual(items[0].host, "rapidgator.net")
        self.assertFalse([url for url in shown(items) if url.startswith(SITE)])

    def test_games_and_programs_with_group_tags_and_other_word_order(self) -> None:
        cases = (("Stellar Drift Deluxe Edition Free Download", "Stellar.Drift.Deluxe.v1.4.2-RUNE.rar"),
                 ("PhotoTool 5.1 for Windows", "phototool_5.1_setup.exe"), ("Études – Zoë Quartet", "Zoe_Quartet-Etudes-2024.zip"))
        for title, name in cases:
            with self.subTest(name):
                html = page(title, f"<h1>{title}</h1>" + anchor(f"https://mediafire.com/file/x1/{name}/file", name) + anchor("/games/77/another-thing", "Another Thing"))
                items = ranked(html, "https://games.example/games/12/own")
                self.assertEqual((items[0].host, items[0].is_best), ("mediafire.com", True))
                self.assertGreaterEqual(items[0].score, 95)

    def test_a_hosted_file_with_another_name_is_not_hidden(self) -> None:
        links = anchor(rapidgator("BiduleInstaller.rar"), "BiduleInstaller.rar")
        self.assertIn(rapidgator("BiduleInstaller.rar"), [i.target_url for i in ranked(release(166465, links), HELL) if i.score >= 55])


class ListingTests(unittest.TestCase):
    def test_artist_search_and_category_pages_keep_their_releases(self) -> None:
        for path, title in (("/artist/Pyraxx", "Pyraxx"), ("/home?t=pyraxx", "Search"), ("/genre/hardcore", "Hardcore")):
            with self.subTest(path):
                items = ranked(page(f"FLAC Attack {title}", f"<h1>{title}</h1>{others(0)}"), SITE + path)
                self.assertEqual(len(shown(items)), len(RELEASES))

    def test_a_listing_with_a_host_link_for_each_release_keeps_them(self) -> None:
        rows = "".join(anchor(f"/download/{n}/{slug}", label) + anchor(f"https://rapidgator.net/file/{n:032x}", "Rapidgator")
                       for n, (slug, label, _) in RELEASES.items())
        items = ranked(page("FLAC Attack hardcore", f"<h1>Hardcore</h1>{rows}"), f"{SITE}/download/12/hardcore")
        self.assertEqual(len([url for url in shown(items) if url.startswith(SITE)]), len(RELEASES))


class FormatLinkTests(unittest.TestCase):
    PAGE = "https://coreradio.online/singles/58877-ladrones-perdido-single-2026"
    HASH = "YUhSMGNITTZMeTl6TG1OdmNtVnlZV1JwYnk1dmJteHBibVV2"

    def test_format_labels_that_lead_to_a_gateway_are_the_downloads(self) -> None:
        body = (f"<ul><li><a href='/send-a-release'>SEND A RELEASE</a></li><li><a href='/flac'>FLAC</a></li></ul><h1>Ladrones - Perdido</h1>"
                f"<b><a href='https://get.coreradio.online/?hash={self.HASH}1' title='DOWNLOAD MP3, 320 KBPS'>MP3, 320 KBPS</a></b>"
                f"<b><a href='https://get.coreradio.online/?hash={self.HASH}2' title='DOWNLOAD FLAC'>FLAC</a></b>"
                f"<b><a href='/engine/go.php?url={self.HASH}3' title='DOWNLOAD FLAC (MIRROR #2)'>#2</a></b>"
                "<a href='/xfsearch/quality/FLAC/'>FLAC</a><a href='/send-a-release'>SEND A RELEASE</a>")
        items = ranked(page("Ladrones - Perdido [single] (2026) » CORE RADIO", body), self.PAGE)
        self.assertEqual({item.text for item in items if item.category == "high_utility"}, {"MP3, 320 KBPS", "FLAC", "DOWNLOAD FLAC (MIRROR #2)"})
        self.assertTrue(all(self.HASH in url for url in shown(items)))
        self.assertEqual([item.text for item in items if item.is_best], ["FLAC"])

    def test_one_format_link_is_starred_and_the_feed_is_not_a_download(self) -> None:
        url = "https://getrockmusic.net/91656-autumns-child-mercury-maze.html"
        body = (f"<article><h1>Autumn's Child - Mercury Maze</h1><a href='/index.php?do=go&url={self.HASH}'>MP3 320</a></article>"
                "<a href='/rss.xml'>RSS</a><a href='/site.webmanifest'>App</a>")
        items = ranked(page("Autumn's Child - Mercury Maze - GetRockMusic", body), url)
        self.assertEqual([(item.text, item.is_best) for item in items if item.category != "secondary"], [("MP3 320", True)])
        self.assertLessEqual(max(item.score for item in items if item.target_url.endswith(("rss.xml", "webmanifest"))), 15)

    def test_a_page_about_feeds_keeps_them(self) -> None:
        items = ranked(page("RSS feeds", "<article><h1>RSS feeds</h1><a href='/rss.xml'>All news</a></article>"), "https://news.example/feeds")
        self.assertGreater(items[0].score, 15)

    def test_the_site_home_page_stars_no_format_and_keeps_its_posts(self) -> None:
        posts = "".join(f"<h2><a href='/{n}-band-album-{n}.html'>Band - Album {n}</a></h2><a href='/index.php?do=go&url={self.HASH}{n}'>MP3 320</a>"
                        for n in range(4))
        items = ranked(page("GetRockMusic", f"<main>{posts}</main><a href='/rss.xml'>RSS</a>"), "https://getrockmusic.net/")
        self.assertFalse([item for item in items if item.is_best and item.text == "MP3 320"])
        self.assertEqual(len([item for item in items if item.target_url.endswith(".html") and not item.is_chrome]), 4)

    def test_programs_are_starred_for_this_computer_not_by_page_order(self) -> None:
        body = f"<article><h1>Tool</h1><a href='/go.php?url={self.HASH}1'>DMG</a><a href='/go.php?url={self.HASH}2'>EXE</a></article>"
        self.assertFalse([i for i in ranked(page("Tool", body), "https://tool.example/tool") if i.is_best and i.text == "DMG"])

    def test_encrypted_redirect_labelled_download_cd(self) -> None:
        body = ("<nav><a href='/fm-release/'>Releases FM</a></nav><article><h1>Very Audiophile</h1>"
                f"<a href='/index.php?do=go&encryptedurl={self.HASH}'>Download CD</a></article>")
        items = ranked(page("VA - Very Audiophile (2004)", body), "https://flacmusic.info/8350-very-audiophile-2004.html")
        self.assertEqual([url.split("?")[0] for url in shown(items)], ["https://flacmusic.info/index.php"])

    def test_labels(self) -> None:
        for text in ("FLAC", "MP3, 320kbps", "MP3 320 kbps", "WEB-DL 1080p", "EPUB", "FLAC 24bit / 96 kHz", "x264 720p MKV", "Download CD", "DOWNLOAD FLAC (MIRROR #2)"):
            self.assertTrue(is_format_label(text), text)
        for text in ("", "Music", "320", "Download", "Flac Attack", "How to play FLAC", "JSON", "SHA256", "HD video"):
            self.assertFalse(is_format_label(text), text)

    def test_tags_and_repositories_are_not_gateways(self) -> None:
        for url in ("https://coreradio.online/flac", "https://coreradio.online/tags/flac?url=" + self.HASH, "https://xiph.org/flac/",
                    "https://github.com/xiph/flac", "https://coreradio.online/download/flac/"):
            self.assertFalse(is_gateway(url, self.PAGE), url)


class MenuStarTests(unittest.TestCase):
    def test_sending_a_release_or_a_release_section_is_never_starred(self) -> None:
        for text in ("SEND A RELEASE", "Submit your music", "Upload a file", "Releases FM", "New releases"):
            with self.subTest(text):
                self.assertFalse(star_likely([link("about", 30), link("menu", 30, text=text)], "https://tool.example/", says(1, is_file=False)))

    def test_release_pages_of_a_program_still_are(self) -> None:
        for text in ("Releases", "Latest release", "Release 2.4", "Releases page", "Get MyApp"):
            with self.subTest(text):
                self.assertTrue(star_likely([link("about", 30), link("menu", 30, text=text)], "https://tool.example/", says(1, is_file=False)))


if __name__ == "__main__":
    unittest.main()

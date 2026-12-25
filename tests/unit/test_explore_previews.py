"""Preview-heavy pages should expose file actions without promoting page furniture."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from engine.button_follower import _CANDIDATES, follow, pick
from engine.explore_orchestrator import _evaluate_page_gate, _parse_html, orchestrate_explore, rank_page_links
from engine.shortlink_resolver import RecursiveShortlinkResolver
from tests.unit.test_button_follower_v2 import _MockPage, _cand

PREVIEW = '<a href="/preview.jpg"><img src="/preview.jpg" alt="Preview"></a>'


def rank(html, url="https://site.test/downloads"):
    html = "<title>Alpha downloads</title>" + PREVIEW + html
    return rank_page_links(_parse_html(html, url), html, url, contextual=True)[0]


class PreviewRouting(unittest.TestCase):
    def test_unlock_heading_survives_preview_clutter_but_not_a_real_file(self):
        url = "https://site.test/mod"
        html = '<h3>Sign in to unlock this download</h3>' + PREVIEW * 4
        for extra, expected in [("", "login_gate"), ('<a href="/alpha.zip">Download</a>', None)]:
            page = html + extra
            gate, _ = _evaluate_page_gate(_parse_html(page, url), page, url, 200,
                                          used_headless=True, static_signals=[])
            self.assertEqual(gate, expected)

    def test_release_listing_only_promotes_matching_versioned_child(self):
        items = rank('<a href="/downloads/alpha-330">Alpha 3.3.0</a>'
                     '<a href="/downloads/alpha-330">273 comments</a>'
                     '<a href="https://ad.test/downloads/alpha-20">Alpha 2.0</a>')
        self.assertEqual(items[0].text, "Alpha 3.3.0")
        self.assertGreater(items[0].score, max(i.score for i in items[1:]))

    def test_article_resolver_does_not_follow_unrelated_links(self):
        url = "https://site.test/downloads/alpha-330"
        resolver = RecursiveShortlinkResolver()
        body = '<a href="https://unrelated.test/post">Footer</a>'
        with patch.object(resolver, "_fetch", AsyncMock(return_value=(200, "text/html", {}, body, url))):
            final, _ = asyncio.run(resolver.resolve_chain(url))
        self.assertEqual(final, url)

    def test_creator_post_and_profile_have_different_intent(self):
        items = rank('<article><a href="https://patreon.com/posts/123">Download - Free</a>'
                     '<a href="https://patreon.com/profile">Download - Free</a></article>')
        self.assertEqual(items[0].target_url, "https://patreon.com/posts/123")
        self.assertLessEqual(next(i.score for i in items if i.target_url.endswith("profile")), 15)

    def test_shop_is_only_a_navigation_candidate(self):
        items = rank('<h5>External Download Links:</h5>'
                     '<a title="External Download - https://ko-fi.com/author/shop">Ko-fi.com</a>')
        self.assertEqual(items[0].category, "candidate")
        self.assertFalse(items[0].is_best)

    def test_gallery_preserves_images_but_surfaces_package(self):
        def gallery(names):
            entries = [SimpleNamespace(item_id=n, display_name=n, direct_url="https://cdn.test/" + n,
                                       metadata={}) for n in names]
            with patch("engine.gallery_extractor.GalleryExtractor") as extractor:
                extractor.return_value.enumerate.return_value = {"resolved_items": entries}
                return orchestrate_explore("https://site.test/post")["elements"]

        images = ["cover.png", "back.jpg"]
        self.assertEqual([i["text"] for i in gallery(images)], images)
        mixed = gallery(images + ["release.package"])
        self.assertEqual([i["text"] for i in mixed], ["release.package", *images])
        self.assertEqual(mixed[1]["payload_role"], "page_media")

    def test_sidebar_only_allows_explicit_free_button(self):
        items = rank('<aside><h3>Download</h3><button class="btn-download locked">Upgrade To Unlock</button>'
                     '<button class="btn-download">Free Downloads Standard Speed</button></aside>')
        self.assertEqual(items[0].text, "Free Downloads Standard Speed")
        self.assertFalse(items[0].is_chrome)
        buttons = [dict(_cand(i, "Free Downloads", tag="button", classes=classes), dom_region="aside")
                   for i, classes in enumerate([["btn-download", "locked"], ["btn-download"]])]
        best, rejected = pick(buttons, "https://site.test/mod", set(), set())
        self.assertEqual(best["index"], 1)
        self.assertEqual(len(rejected), 1)

    def test_delayed_button_and_provider_handoff(self):
        url, target = "https://site.test/mod", "https://modsfire.com/file123"
        page = _MockPage(url)
        plugins = Mock()
        plugins.provider_for.side_effect = lambda u: "modsfire" if u == target else "generic"

        looks, evaluate = [], page.evaluate

        async def hydrate(script, *args):
            looks.append(script)
            if looks.count(_CANDIDATES) == 3:
                page._pages_map[url] = [_cand(1, "Free Downloads", tag="button")]
            return await evaluate(script, *args)

        async def click(p, _index):
            p._pages_map[url] = [_cand(2, "Download", target)]
            p._load_event.set()

        page.evaluate = hydrate
        page._click_handler = click
        with patch("engine.browser_solver.list_verdicts", return_value=AsyncMock(return_value=False)):
            result = asyncio.run(follow(page, url, button_hint={"tag": "button", "text": "Free Downloads"},
                                        plugins=plugins))
        self.assertEqual(result.plugin_provider, "modsfire")
        self.assertEqual(result.final_url, target)
        self.assertIsNone(result.direct_url)

"""Regression tests for YouTube shortlink bypass and Tier-0 plugin Explore metadata."""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from engine.element_scorer import MatrixElement
from engine.errors import NeedsUser
from engine.explore_orchestrator import orchestrate_explore
from engine.models import ResolvedItem
from engine.plugins import _filter_by_selected_item_ids
from engine.shortlink_resolver import RecursiveShortlinkResolver


class ExploreMegaAndShortlinkFixesTests(unittest.TestCase):
    def test_shortlink_terminal_target_covers_extractor_index_and_keeps_shortlinks(self):
        resolver = RecursiveShortlinkResolver()
        for url in (
            "https://www.youtube.com/watch?v=0g3mRab6bLc",
            "https://youtu.be/0g3mRab6bLc",
            "https://music.youtube.com/watch?v=0g3mRab6bLc",
            "https://vimeo.com/123456789",
            "https://www.dailymotion.com/video/x8abcde",
            "https://odysee.com/@channel:1/video:2",
            "https://rumble.com/v12345-test.html",
            "https://www.bilibili.com/video/BV1xx411c7mD",
            "https://www.deviantart.com/user/art/123",
        ):
            self.assertTrue(resolver._is_terminal_target(url), f"expected terminal: {url}")

        for short_url in (
            "https://ouo.io/ZmmQINQ",
            "https://bit.ly/3abcde",
            "https://t.co/xyz123",
            "https://linkvertise.com/12345/test",
            "https://myblog.blogspot.com/2025/safelink.html",
            "https://www.youtube.com/redirect?q=https://example.com",
            "https://notmega.nz.example.com/file",
            "https://mybox.com.example/page",
        ):
            self.assertFalse(resolver._is_terminal_target(short_url), f"expected non-terminal: {short_url}")

    def test_matrix_element_roundtrips_item_id(self):
        elem = MatrixElement(
            id="e1",
            tag="a",
            text="sample.part1.rar",
            target_url="https://mega.nz/folder/abc#key",
            host="mega.nz",
            score=95,
            category="high_utility",
            item_id="node1",
        )
        rebuilt = MatrixElement.from_dict(elem.to_dict())
        self.assertEqual(rebuilt.item_id, "node1")

    def test_tier0_plugin_explore_enumerates_folder_title_item_ids_and_sorts_parts(self):
        folder_url = "https://mega.nz/folder/ZJpEDRzI#j9_bpUomMRZmbF6Qs1MZ3Q"
        items = [
            ResolvedItem(
                provider="mega",
                source_url=folder_url,
                display_name="Cool Release",
                relative_path="Cool Release",
                size=None,
                direct_url=None,
                item_id="folder:root1",
                metadata={"handle": "ZJpEDRzI", "node": "root1", "parent_id": None, "type": "folder"},
            ),
            ResolvedItem(
                provider="mega",
                source_url=folder_url,
                display_name="GAME_R18.part4.rar",
                relative_path="Cool Release/GAME_R18.part4.rar",
                size=366_584_166,
                direct_url=None,
                item_id="n4",
                metadata={"handle": "ZJpEDRzI", "node": "n4", "parent_id": "root1", "type": "file"},
            ),
            ResolvedItem(
                provider="mega",
                source_url=folder_url,
                display_name="GAME_R18.part2.rar",
                relative_path="Cool Release/GAME_R18.part2.rar",
                size=3_221_225_472,
                direct_url=None,
                item_id="n2",
                metadata={"handle": "ZJpEDRzI", "node": "n2", "parent_id": "root1", "type": "file"},
            ),
            ResolvedItem(
                provider="mega",
                source_url=folder_url,
                display_name="GAME_R18.part3.rar",
                relative_path="Cool Release/GAME_R18.part3.rar",
                size=3_221_225_472,
                direct_url=None,
                item_id="n3",
                metadata={"handle": "ZJpEDRzI", "node": "n3", "parent_id": "root1", "type": "file"},
            ),
            ResolvedItem(
                provider="mega",
                source_url=folder_url,
                display_name="GAME_R18.part1.rar",
                relative_path="Cool Release/GAME_R18.part1.rar",
                size=3_221_225_472,
                direct_url=None,
                item_id="n1",
                metadata={"handle": "ZJpEDRzI", "node": "n1", "parent_id": "root1", "type": "file"},
            ),
        ]
        plugins = MagicMock()
        plugins.provider_for.return_value = "mega"
        plugins.has_operation.return_value = True
        plugins.enumerate.return_value = items

        res = orchestrate_explore(folder_url, plugins=plugins)
        plugins.enumerate.assert_called_once_with(folder_url)
        plugins.resolve.assert_not_called()

        self.assertEqual(res["title"], "Cool Release")
        elems = res["elements"]
        self.assertEqual(len(elems), 4)
        self.assertEqual([e["multipart_part"] for e in elems], [1, 2, 3, 4])
        self.assertEqual([e["item_id"] for e in elems], ["n1", "n2", "n3", "n4"])
        self.assertTrue(all(e["is_multipart"] is True for e in elems))
        self.assertTrue(all(e["multipart_total"] == 4 for e in elems))
        self.assertTrue(all(e["package_name"] for e in elems))
        self.assertTrue(all(e["target_url"] == folder_url for e in elems))
        self.assertTrue(all(e["source_url"] == folder_url for e in elems))
        self.assertTrue(all(e["group_path"] == [] for e in elems))
        self.assertFalse(any(e["is_best"] for e in elems))
        self.assertEqual(elems[0]["size_hint"], "3.0 GB")
        self.assertEqual(elems[3]["size_hint"], "349.6 MB")

    def test_tier0_requires_true_has_operation_and_propagates_enumerate_countdown(self):
        plugins = MagicMock()
        plugins.provider_for.return_value = "sharemods"
        plugins.resolve.side_effect = NeedsUser("wait", "browser_handoff", {"reason": "countdown_gate"})
        result = orchestrate_explore("https://sharemods.com/abc123", plugins=plugins)
        self.assertEqual(result["gate_type"], "countdown_gate")
        plugins.enumerate.assert_not_called()

        plugins2 = MagicMock()
        plugins2.provider_for.return_value = "sharemods"
        plugins2.has_operation.return_value = True
        plugins2.enumerate.side_effect = NeedsUser("wait", "browser_handoff", {"reason": "countdown_gate"})
        result2 = orchestrate_explore("https://sharemods.com/xyz789", plugins=plugins2)
        self.assertEqual(result2["gate_type"], "countdown_gate")
        plugins2.resolve.assert_not_called()

    def test_tier0_uses_direct_url_as_source_url_when_use_source_is_false(self):
        folder_url = "https://example.test/folder/abc"
        d1 = "https://cdn.example.test/a.bin"
        d2 = "https://cdn.example.test/b.bin"
        plugins = MagicMock()
        plugins.provider_for.return_value = "examplehost"
        plugins.has_operation.return_value = False
        plugins.resolve.return_value = [
            ResolvedItem(provider="examplehost", source_url=folder_url, display_name="a.bin", relative_path="a.bin", direct_url=d1),
            ResolvedItem(provider="examplehost", source_url=folder_url, display_name="b.bin", relative_path="b.bin", direct_url=d2),
        ]
        res = orchestrate_explore(folder_url, plugins=plugins)
        elems = res["elements"]
        self.assertEqual(len(elems), 2)
        self.assertEqual(elems[0]["target_url"], d1)
        self.assertEqual(elems[0]["source_url"], d1)
        self.assertEqual(elems[1]["target_url"], d2)
        self.assertEqual(elems[1]["source_url"], d2)

    def test_filter_by_selected_item_ids_matches_id_or_path_and_preserves_single_item(self):
        items = [
            ResolvedItem(provider="onedrive", source_url="https://1drv.ms/f/x", display_name="a.zip", relative_path="sub/a.zip", item_id="id-a"),
            ResolvedItem(provider="onedrive", source_url="https://1drv.ms/f/x", display_name="b.zip", relative_path="sub/b.zip", item_id="id-b"),
        ]
        self.assertEqual(
            [i.item_id for i in _filter_by_selected_item_ids(items, {"selected_item_ids": ["id-b"]})],
            ["id-b"],
        )
        self.assertEqual(
            [i.item_id for i in _filter_by_selected_item_ids(items, {"selected_item_ids": "sub/a.zip"})],
            ["id-a"],
        )
        single = [ResolvedItem(provider="direct", source_url="https://x.test/f.zip", display_name="f.zip", relative_path="f.zip", item_id=None)]
        self.assertEqual(
            _filter_by_selected_item_ids(single, {"selected_item_ids": ["other-id"]}),
            single,
        )

    def test_shortlink_rejects_ad_tablink_loop_and_html_xfilesharing_page(self):
        import asyncio
        from engine.shortlink_resolver import _is_ad_interstitial_url

        start_url = "https://blog.example.org/post-download/"
        tablink = "https://adredir.example.net/"
        ad_landing = (
            "https://lander.example.net/pi/land_1/"
            "?utm_campaign=tablink_adbuster_blog.example.org&bnid=land_1&land=land_1&crID=1&zID=2&xapp=%7Bxapp%7D"
        )
        self.assertTrue(_is_ad_interstitial_url(ad_landing))
        self.assertFalse(_is_ad_interstitial_url("https://cdn.example.org/file.7z"))

        # (1a) Ad/tablink loop returns start_url honestly instead of promoting the ad HTML landing page.
        def ad_loop_fetcher(u: str):
            if u == start_url:
                return 200, "text/html; charset=UTF-8", {}, f'<a href="{tablink}">Continue</a>', start_url
            if u == tablink:
                return 302, "text/html; charset=UTF-8", {"Location": ad_landing}, "", tablink
            return 302, "text/html; charset=UTF-8", {"Location": tablink}, "", ad_landing

        resolver = RecursiveShortlinkResolver()
        resolver.http_fetcher = ad_loop_fetcher
        final_url, hops = asyncio.run(resolver.resolve_chain(start_url, max_hops=6))
        self.assertEqual(final_url, start_url)
        self.assertTrue(any(h.strategy == "loop_detected" and "Unresolved HTML/ad" in (h.error or "") for h in hops))

        # (1b) Dead-end ad/tablink landing page is also rejected back to start_url.
        def ad_deadend_fetcher(u: str):
            if u == start_url:
                return 200, "text/html; charset=UTF-8", {}, f'<a href="{tablink}">Continue</a>', start_url
            if u == tablink:
                return 302, "text/html; charset=UTF-8", {"Location": ad_landing}, "", tablink
            return 200, "text/html; charset=UTF-8", {}, "<html><title>Promo</title></html>", ad_landing

        resolver.http_fetcher = ad_deadend_fetcher
        final_url_de, hops_de = asyncio.run(resolver.resolve_chain(start_url, max_hops=6))
        self.assertEqual(final_url_de, start_url)
        self.assertTrue(any(h.strategy == "ad_interstitial_rejected" and h.status == "aborted" for h in hops_de))

        # (2) _choose_best_target filters out tablink/ad-macro interstitial links.
        best = resolver._choose_best_target([ad_landing, "https://files.example.org/real.zip"], start_url)
        self.assertEqual(best, "https://files.example.org/real.zip")

        # (3) XFileSharing 12-char ID path with .7z is NOT assumed terminal, while CDN URLs stay fast-path terminal.
        xf_url = "https://filehost.example.org/3zyuti6k57ms/sample_editor.7z"
        self.assertFalse(resolver._is_terminal_target(xf_url))
        self.assertTrue(resolver._is_terminal_target("https://cdn.example.org/3zyuti6k57ms/sample_editor.7z"))
        self.assertTrue(resolver._is_terminal_target("https://example.org/downloads/sample_editor.7z"))

        def xf_html_fetcher(u: str):
            return 200, "text/html; charset=UTF-8", {}, "<html><title>Download sample</title></html>", u

        xf_resolver = RecursiveShortlinkResolver()
        xf_resolver.http_fetcher = xf_html_fetcher
        xf_final, xf_hops = asyncio.run(xf_resolver.resolve_chain(xf_url, max_hops=3))
        self.assertEqual(xf_final, xf_url)
        self.assertTrue(any(h.strategy == "html_landing_page" and h.status == "aborted" for h in xf_hops))

        # Real binary response on the same path shape terminates cleanly on hop 1 without aborting.
        def xf_bin_fetcher(u: str):
            return 200, "application/x-7z-compressed", {}, "", u

        bin_resolver = RecursiveShortlinkResolver()
        bin_resolver.http_fetcher = xf_bin_fetcher
        bin_final, bin_hops = asyncio.run(bin_resolver.resolve_chain(xf_url, max_hops=3))
        self.assertEqual(bin_final, xf_url)
        self.assertEqual(bin_hops, [])

    def test_shortlink_aborts_cloudflare_email_protection_and_signup_redirects(self):
        import asyncio
        from engine.shortlink_resolver import is_cloudflare_utility_url

        cf_email = "https://ddlbase.example/cdn-cgi/l/email-protection"
        cf_signup = "https://dash.cloudflare.com/sign-up?utm_source=email_protection"
        self.assertTrue(is_cloudflare_utility_url(cf_email))
        self.assertTrue(is_cloudflare_utility_url(cf_signup))
        self.assertTrue(is_cloudflare_utility_url("https://example.org/?utm_source=email_protection"))
        self.assertFalse(is_cloudflare_utility_url("https://cdn.example.org/movie.mkv"))

        # Direct entry aborts immediately without fetching.
        called = False

        def boom_fetcher(u: str):
            nonlocal called
            called = True
            return 200, "text/html", {}, "", u

        resolver = RecursiveShortlinkResolver()
        resolver.http_fetcher = boom_fetcher
        final_u, hops = asyncio.run(resolver.resolve_chain(cf_email, max_hops=5))
        self.assertFalse(called)
        self.assertEqual(final_u, cf_email)
        self.assertEqual(hops[0].strategy, "cloudflare_utility_rejected")
        self.assertEqual(hops[0].status, "aborted")

        # Redirect onto dash.cloudflare.com/sign-up aborts and reverts to start_url.
        start = "https://example.org/go/1"

        def redir_fetcher(u: str):
            return 302, "text/html", {"Location": cf_signup}, "", u

        resolver2 = RecursiveShortlinkResolver()
        resolver2.http_fetcher = redir_fetcher
        final_r, hops_r = asyncio.run(resolver2.resolve_chain(start, max_hops=5))
        self.assertEqual(final_r, start)
        self.assertEqual(hops_r[-1].strategy, "cloudflare_utility_rejected")
        self.assertEqual(hops_r[-1].status, "aborted")

        # _choose_best_target excludes email-protection and dash.cloudflare.com links.
        self.assertEqual(
            resolver2._choose_best_target([cf_email, cf_signup, "https://files.example.org/real.mkv"], start),
            "https://files.example.org/real.mkv",
        )

    def test_embedded_shortlink_target_unwraps_ouo_qs_and_blocks_same_host_loop(self):
        from engine.explore_orchestrator import _embedded_shortlink_target

        self.assertEqual(
            _embedded_shortlink_target("https://ouo.io/qs/RfFOqTB9?s=https://s.coreradio.online/63dmwov?407Q"),
            "https://s.coreradio.online/63dmwov?407Q",
        )
        self.assertIsNone(
            _embedded_shortlink_target("https://ouo.io/qs/abc?s=https://ouo.io/other"),
        )

    def test_format_mirror_stays_behind_primary_on_score_tie(self):
        from engine.explore_orchestrator import _parse_html, rank_page_links

        url = "https://coreradio.online/singles/123-demo"
        html = (
            "<html><head><title>Band - Song (2026)</title></head><body><article>"
            "<a href='https://get.coreradio.online/?hash=aHR0cHM6Ly9leGFtcGxlLmNvbS9tcDM=' "
            "title='DOWNLOAD MP3, 320 KBPS'>MP3, 320 KBPS</a>"
            "<a href='https://coreradio.online/engine/go.php?url=aHR0cHM6Ly9vdW8uaW8vcXMvYWJjP3M9aHR0cHM6Ly9zLmNvcmVyYWRpby5vbmxpbmUvMQ==' "
            "title='DOWNLOAD MP3, 320 KBPS (MIRROR #2)'>#2</a>"
            "<a href='https://get.coreradio.online/?hash=aHR0cHM6Ly9leGFtcGxlLmNvbS9mbGFj' "
            "title='DOWNLOAD FLAC'>FLAC</a>"
            "</article></body></html>"
        )
        items, _ = rank_page_links(_parse_html(html, url), html, url, contextual=True)
        shown = [item.text for item in items if item.category == "high_utility" and not item.is_chrome]
        self.assertEqual(shown[0], "FLAC")
        self.assertLess(
            shown.index("MP3, 320 KBPS"),
            shown.index("DOWNLOAD MP3, 320 KBPS (MIRROR #2)"),
            f"mirror sorted ahead of primary: {shown}",
        )


if __name__ == "__main__":
    unittest.main()

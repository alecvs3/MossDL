"""A FitGirl-style release page: the game, not a language pack or sidebar cover, is the best match."""
from __future__ import annotations

import unittest

from engine.dom_cleaner import DomCleaner
from engine.element_scorer import ElementScorer

STEM = "Cyberpunk_2077_--_fitgirl-repacks.site_--_"


def _page() -> str:
    links = []
    for host, path in (("datanodes.to", "dn"), ("fuckingfast.co", "ff"), ("filekeeper.net", "fk")):
        for part in range(1, 7):
            name = f"{STEM}.part{part:02d}.rar"
            links.append(f'<a href="https://{host}/{path}{part}/{name}">{name}</a>')
        links.append(f'<a href="https://{host}/{path}es/fg-selective-spanish-vo.bin">fg-selective-spanish-vo.bin</a>')
    covers = "".join(
        f'<a href="https://fitgirl-repacks.site/{g}/"><img src="https://fitgirl-repacks.site/{g}.jpg"></a>'
        for g in ("red-dead-redemption-2", "grand-theft-auto-v")
    )
    return (
        "<html><head><title>Cyberpunk 2077 – FitGirl Repacks</title></head><body>"
        f"<main><article><h1>Cyberpunk 2077</h1><h3>Download Mirrors</h3>{''.join(links)}</article></main>"
        f"<aside>{covers}</aside></body></html>"
    )


class ExploreRankingTests(unittest.TestCase):
    def setUp(self) -> None:
        url = "https://fitgirl-repacks.site/cyberpunk-2077/"
        cleaner = DomCleaner(base_url=url)
        cleaner.feed(_page())
        self.scored = ElementScorer.score_all(cleaner.elements, source_url=url, page_title=cleaner.page_title or "")

    def test_game_archive_is_best_not_language_pack(self) -> None:
        best = [e for e in self.scored if e.is_best]
        self.assertTrue(best, "a winner is chosen")
        self.assertTrue(all(".part" in (e.filename_hint or e.target_url) for e in best))
        self.assertEqual(len({e.mirror_host or e.host for e in best}), 1, "only one mirror is starred")
        packs = [e for e in self.scored if "fg-selective" in e.target_url]
        self.assertTrue(packs)
        self.assertTrue(all(not e.is_best for e in packs))
        self.assertLess(max(e.score for e in packs), max(e.score for e in best))

    def test_language_packs_are_downloadable_files(self) -> None:
        packs = [e for e in self.scored if "fg-selective" in e.target_url]
        self.assertTrue(all(e.file_kind == "archives" for e in packs), [e.file_kind for e in packs])

    def test_sidebar_covers_never_reach_detected_downloads(self) -> None:
        covers = [e for e in self.scored if "red-dead" in e.target_url or "grand-theft" in e.target_url]
        self.assertTrue(all(e.category != "high_utility" for e in covers), [(e.target_url, e.category) for e in covers])

    def test_mirrors_of_one_release_share_a_logical_group(self) -> None:
        parts = [e for e in self.scored if ".part" in e.target_url]
        groups = {e.logical_group_id for e in parts}
        self.assertEqual(len(groups), 1, groups)
        self.assertEqual({e.mirror_host or e.host for e in parts}, {"datanodes.to", "fuckingfast.co", "filekeeper.net"})


class JsButtonAndFollowerTests(unittest.TestCase):
    def test_js_download_button_beats_tiktok_and_empty_button_is_not_download_link(self) -> None:
        from engine.button_follower import _match_hint, pick

        url = "https://ankergames.net/game/being-a-dik"
        html = (
            "<html><head><title>Being a DIK – AnkerGames</title></head><body>"
            "<main>"
            "<button id='dl-main' class='btn primary'>Download</button>"
            "<button class='icon-only'></button>"
            "<a href='https://www.tiktok.com/@ankergames'>Follow us on TikTok</a>"
            "</main></body></html>"
        )
        cleaner = DomCleaner(base_url=url)
        cleaner.feed(html)
        scored = ElementScorer.score_all(cleaner.elements, source_url=url, page_title=cleaner.page_title or "")

        dl_btn = next(e for e in scored if e.element_id == "dl-main")
        tiktok = next(e for e in scored if "tiktok.com" in e.target_url)
        empty_btn = next(e for e in scored if "icon-only" in e.element_classes)

        self.assertGreaterEqual(dl_btn.score, 50, "JS Download button must not be stuck at 25%")
        self.assertEqual(dl_btn.category, "candidate")
        self.assertEqual(tiktok.score, 0, "Social follow link must not receive storage-host bonus")
        self.assertNotEqual(empty_btn.text, "Download Link")
        self.assertEqual(empty_btn.score, 0)

        # button_follower.pick must pick "Download", reject TikTok as social, and sort near-misses before hidden.
        candidates = [
            {"index": 0, "tag": "a", "text": "Hidden menu", "href": "", "id": "", "classes": [], "disabled": False, "visible": False, "area": 100},
            {"index": 1, "tag": "a", "text": "Follow us on TikTok", "href": "https://www.tiktok.com/@ankergames", "id": "", "classes": [], "disabled": False, "visible": True, "area": 5000},
            {"index": 2, "tag": "button", "text": "Download", "href": "", "id": "dl-main", "classes": ["btn", "primary"], "disabled": False, "visible": True, "area": 2400},
            {"index": 3, "tag": "button", "text": "Download Link", "href": "", "id": "dl-alt", "classes": ["btn"], "disabled": False, "visible": True, "area": 1200},
        ]
        best, rejected = pick(candidates, url, tried=set(), blocked=set())
        self.assertIsNotNone(best)
        self.assertEqual(best["id"], "dl-main")
        tiktok_rej = next(r for r in rejected if "tiktok" in r["url"])
        self.assertEqual(tiktok_rej["reason"], "social/community link")
        # Scored outscored candidate ("Download Link") must appear before "hidden".
        reasons = [r["reason"] for r in rejected]
        self.assertLess(reasons.index(next(r for r in reasons if "outscored" in r)), reasons.index("hidden"))

        # _match_hint selects the exact clicked button by id even if another button is larger.
        matched = _match_hint(candidates, {"element_id": "dl-alt", "text": "Download Link", "tag": "button", "classes": ["btn"]}, set(), set())
        self.assertIsNotNone(matched)
        self.assertEqual(matched["id"], "dl-alt")


if __name__ == "__main__":
    unittest.main()

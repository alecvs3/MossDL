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
        self.assertIn(dl_btn.category, {"candidate", "high_utility"})
        self.assertLessEqual(tiktok.score, 20, "Social follow link must not receive storage-host bonus")
        self.assertNotEqual(empty_btn.text, "Download Link")
        self.assertLessEqual(empty_btn.score, 20)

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

    def test_multilingual_download_buttons_and_duplicate_region_priority(self) -> None:
        from engine.explore_mirror_rows import _title_tokens, rank_download_controls

        url = "https://example.org/niubi-repack.html"
        html = (
            "<html><head><title>NIUBI Скачать</title></head><body>"
            "<main><article>"
            "<button id='ru-dl'>Скачать</button>"
            "<button id='pt-dl'>Baixar</button>"
            "<button id='zh-dl'>下载</button>"
            "<a href='https://example.org/go/1'>Download</a>"
            "</article></main>"
            "<a href='https://example.org/go/1'>Download</a>"
            "</body></html>"
        )
        cleaner = DomCleaner(base_url=url)
        cleaner.feed(html)
        scored = ElementScorer.score_all(cleaner.elements, source_url=url, page_title=cleaner.page_title or "")
        for eid in ("ru-dl", "pt-dl", "zh-dl"):
            btn = next(e for e in scored if e.element_id == eid)
            self.assertGreaterEqual(btn.score, 50, f"{eid} must score as high-intent download control")

        self.assertIn("скачать", _title_tokens("NIUBI Скачать"))
        self.assertIn("下载", _title_tokens("NIUBI 下载"))
        rank_download_controls(cleaner.elements, scored, page_title=cleaner.page_title or "", source_url=url)
        # Ensure duplicate anchor keeps article evidence (not overwritten by trailing bare body copy).
        go_items = [e for e in scored if e.target_url == "https://example.org/go/1"]
        self.assertTrue(any(e.dom_region == "article" for e in go_items))


class LocalizedSizeAndDirectDownloadTests(unittest.TestCase):
    def test_localized_size_regex_and_features(self) -> None:
        from engine.element_scorer import _SIZE_RE
        from engine.explore_features import (
            FEATURE_NAMES,
            ExploreFeatureCandidate,
            ExploreFeaturePageContext,
            _has_size_pattern,
            extract_page_features,
        )

        for sample, expected in (
            ("Download 6,69 Гб", "6,69 Гб"),
            ("Download 6.69 GB", "6.69 GB"),
            ("Скачать (512 МБ)", "512 МБ"),
            ("1,2Тб", "1,2Тб"),
            ("1024 байт", "1024 байт"),
        ):
            m = _SIZE_RE.search(sample)
            self.assertIsNotNone(m, sample)
            self.assertEqual(m.group(0), expected)
            self.assertTrue(_has_size_pattern(sample), sample)

        for negative in ("2 to 4", "10 go", "10mbps", "foo2gb"):
            self.assertIsNone(_SIZE_RE.search(negative), negative)
            self.assertFalse(_has_size_pattern(negative), negative)

        feats = extract_page_features(
            [ExploreFeatureCandidate(id="dl", url="https://example.org/file/1", text="Download 6,69 Гб")],
            ExploreFeaturePageContext(page_title="Example Game", source_url="https://example.org/game"),
        )
        self.assertEqual(feats[0][FEATURE_NAMES.index("has_size_hint")], 1.0)

    def test_sized_main_download_anchor_beats_page_media_and_skips_escalation(self) -> None:
        from unittest.mock import MagicMock, patch
        from engine.explore_orchestrator import orchestrate_explore, rank_page_links
        from engine.explore_state_machine import compute_confidence_margin
        from engine.host_capability import host_capability_cache

        url = "https://example.org/games/sample-title"
        html = (
            "<html><head><title>Sample Title на Example</title></head><body>"
            "<script src='/app.js'></script>"
            "<a href='https://pb.example.org/api/files/abc/sample_cover.jpg'>sample_cover.jpg</a>"
            "<main>"
            "<a href='https://example.org/file/abc123?game=xyz'>Download 6,69 Гб</a>"
            "<a href='https://example.org/games/sample-title'>Download 6,69 Гб</a>"
            "<a href='https://doubleclick.net/ad'>Download 6,69 Гб</a>"
            "<a href='https://example.org/upgrade'>Upgrade to Premium Download 6,69 Гб</a>"
            "<a href='https://pb.example.org/api/files/abc/shot1.jpg'>"
            "<img src='https://pb.example.org/api/files/abc/shot1.jpg' alt='Sample'></a>"
            "</main>"
            "<aside><a href='https://example.org/other/1'>Download 1,5 Гб</a></aside>"
            "</body></html>"
        )
        cleaner = DomCleaner(base_url=url)
        cleaner.feed(html)
        cleaner.close()

        # Python scorer directly (parity target for dom_tools.rs)
        py_items = ElementScorer.score_all(cleaner.elements, source_url=url, page_title=cleaner.page_title or "", use_rust=False)
        py_dl = next(e for e in py_items if "/file/abc123" in e.target_url)
        py_jpg = next(e for e in py_items if "sample_cover.jpg" in e.target_url)
        py_self = next(e for e in py_items if e.target_url == url)
        py_upsell = next(e for e in py_items if "/upgrade" in e.target_url)
        py_aside = next(e for e in py_items if "/other/1" in e.target_url)
        self.assertFalse(any("doubleclick.net" in e.target_url for e in py_items))
        self.assertEqual(py_dl.size_hint, "6,69 Гб")
        self.assertGreaterEqual(py_dl.score, 65)
        self.assertGreater(py_dl.score, py_jpg.score)
        self.assertLess(py_self.score, 25)
        self.assertLess(py_upsell.score, 25)
        self.assertLess(py_aside.score, 25)

        # Contextual live ranking path (works with Rust dom_score active too)
        ctx_items, _ = rank_page_links(cleaner, html, url, contextual=True)
        ctx_dl = next(e for e in ctx_items if "/file/abc123" in e.target_url)
        ctx_jpg = next(e for e in ctx_items if "sample_cover.jpg" in e.target_url)
        self.assertGreaterEqual(ctx_dl.score, 80)
        self.assertEqual(ctx_dl.category, "high_utility")
        self.assertEqual(ctx_dl.size_hint, "6,69 Гб")
        self.assertLessEqual(ctx_jpg.score, 35)
        self.assertEqual(ctx_jpg.category, "secondary")
        self.assertEqual(ctx_items[0].target_url, ctx_dl.target_url)
        margin = compute_confidence_margin(ctx_items, has_scripts=True)
        self.assertFalse(margin["low_confidence"])

        # Static HTTP crawl must NOT escalate to Clearcote when the sized download link is present.
        class _Resp:
            status = 200
            headers = {"Content-Type": "text/html; charset=utf-8"}

            def __init__(self, body: str) -> None:
                self._raw = body.encode("utf-8")
                self._pos = 0

            def read(self, n: int = -1) -> bytes:
                if n < 0:
                    chunk, self._pos = self._raw[self._pos:], len(self._raw)
                    return chunk
                chunk = self._raw[self._pos:self._pos + n]
                self._pos += len(chunk)
                return chunk

            def geturl(self) -> str:
                return url

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        host_capability_cache.clear()
        solver = MagicMock()
        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_Resp(html)):
            res = orchestrate_explore(url, solver_daemon=solver)
        solver.render_page_sync.assert_not_called()
        self.assertFalse(res["used_headless"])
        self.assertEqual(res["elements"][0]["target_url"], "https://example.org/file/abc123?game=xyz")
        self.assertGreaterEqual(res["elements"][0]["score"], 80)

    def test_download_is_starting_short_circuits_without_camoufox(self) -> None:
        from unittest.mock import MagicMock, patch
        from engine.explore_orchestrator import orchestrate_explore
        from engine.host_capability import host_capability_cache

        file_url = "https://example.org/file/opaque123?game=xyz"
        dl_err = RuntimeError(
            f'Page.goto: Download is starting\nCall log:\n  - navigating to "{file_url}", waiting until "domcontentloaded"'
        )

        # (a) Probe reveals a .torrent file
        class _TorrentResp:
            status = 206
            headers = {
                "Content-Type": "application/x-bittorrent",
                "Content-Disposition": 'attachment; filename="sample_game.torrent"',
                "Content-Range": "bytes 0-511/40960",
            }

            def read(self, n: int = -1) -> bytes:
                return b"d8:announce20:https://tracker.test"

            def geturl(self) -> str:
                return "https://cdn.example.org/sample_game.torrent"

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        host_capability_cache.clear()
        solver = MagicMock()
        solver.render_page_sync.side_effect = dl_err
        with patch("engine.explore_orchestrator.route_http.urlopen", side_effect=[ConnectionError("closed"), _TorrentResp()]):
            res = orchestrate_explore(file_url, solver_daemon=solver)
        solver.render_page_sync.assert_called_once()
        self.assertFalse(res["terminal"])
        self.assertFalse(res["gated"])
        self.assertEqual(res["outcome"], "direct_file")
        self.assertEqual(res["total_elements"], 1)
        el = res["elements"][0]
        self.assertEqual(el["target_url"], "https://cdn.example.org/sample_game.torrent")
        self.assertEqual(el["file_kind"], "torrents")
        self.assertEqual(el["score"], 100)
        self.assertEqual(el["category"], "high_utility")
        self.assertTrue(el["is_best"])
        self.assertFalse(el["followable"])
        self.assertEqual(el["size_hint"], "40.0 KB")
        self.assertIn("BitTorrent swarm", el["unfollowable_reason"])

        # (b) Probe also fails -> graceful fallback with non-"other" file_kind so UI treats it as a file
        host_capability_cache.clear()
        solver_fb = MagicMock()
        solver_fb.render_page_sync.side_effect = dl_err
        with patch("engine.explore_orchestrator.route_http.urlopen", side_effect=ConnectionError("closed")):
            res_fb = orchestrate_explore(file_url, solver_daemon=solver_fb)
        solver_fb.render_page_sync.assert_called_once()
        self.assertFalse(res_fb["terminal"])
        self.assertEqual(res_fb["outcome"], "direct_file")
        self.assertEqual(res_fb["elements"][0]["target_url"], file_url)
        self.assertEqual(res_fb["elements"][0]["file_kind"], "archives")

        # (c) Forward-compatible structured download response from browser_solver.render_page_sync
        host_capability_cache.clear()
        solver_struct = MagicMock()
        solver_struct.render_page_sync.return_value = {
            "is_direct_download": True,
            "download_url": "https://cdn.example.org/release.zip",
            "suggested_filename": "release.zip",
            "headers": {"Content-Type": "application/zip", "Content-Length": "1048576"},
            "cookies": {"cf_clearance": "abc"},
            "user_agent": "Mozilla/5.0",
            "engine": "clearcote",
        }
        with patch("engine.explore_orchestrator.route_http.urlopen", side_effect=ConnectionError("closed")):
            res_st = orchestrate_explore(file_url, solver_daemon=solver_struct)
        solver_struct.render_page_sync.assert_called_once()
        self.assertEqual(res_st["outcome"], "direct_file")
        self.assertEqual(res_st["elements"][0]["target_url"], "https://cdn.example.org/release.zip")
        self.assertEqual(res_st["elements"][0]["filename_hint"], "release.zip")
        self.assertEqual(res_st["elements"][0]["file_kind"], "archives")
        self.assertEqual(res_st["elements"][0]["size_hint"], "1.0 MB")


class SecurityCheckGateTests(unittest.TestCase):
    _FILECRYPT_GATE_HTML = (
        "<html><head><title>Filecrypt</title></head><body>"
        "<form method='POST' action='https://filecrypt.cc/Container/A1DB8C2A67.html'>"
        "Security Check To continue, please confirm you're not a robot."
        "<input type='hidden' name='cutcaptcha-response' value=''>"
        "<input type='hidden' name='pow_data' value=''>"
        "<input type='hidden' name='pow_nonce' value=''>"
        "</form>"
        "<a href='https://filecrypt.cc/'>logo</a>"
        "<a href='https://filecrypt.cc/abuse.html'>Abuse / DMCA Form</a>"
        "<a href='https://filecrypt.cc/privacy.html'>Privacy Policy</a>"
        "<a href='https://filecrypt.cc/status.html'>Status</a>"
        "</body></html>"
    )

    def test_security_check_form_never_scores_as_core_payload(self) -> None:
        url = "https://filecrypt.cc/Container/A1DB8C2A67.html"
        cleaner = DomCleaner(base_url=url)
        cleaner.feed(self._FILECRYPT_GATE_HTML)
        cleaner.close()

        py_items = ElementScorer.score_all(cleaner.elements, source_url=url, page_title="Filecrypt", use_rust=False)
        gate_form = next(e for e in py_items if e.tag == "form")
        self.assertEqual(gate_form.score, 0)
        self.assertEqual(gate_form.category, "secondary")
        self.assertNotEqual(gate_form.payload_role, "core_payload")
        self.assertFalse(gate_form.is_best)

        # Also cover a CAPTCHA POST <form> with an explicit submit <button>.
        btn_html = self._FILECRYPT_GATE_HTML.replace("</form>", "<button type='submit'>Continue</button></form>")
        btn_cleaner = DomCleaner(base_url=url)
        btn_cleaner.feed(btn_html)
        btn_cleaner.close()
        btn_items = ElementScorer.score_all(btn_cleaner.elements, source_url=url, page_title="Filecrypt", use_rust=False)
        gate_btn = next(e for e in btn_items if e.method == "POST")
        self.assertEqual(gate_btn.score, 0)
        self.assertNotEqual(gate_btn.payload_role, "core_payload")
        self.assertFalse(gate_btn.is_best)

    def test_injected_advert_never_hides_the_security_check(self) -> None:
        from unittest.mock import patch
        from engine import explore_likely
        from engine.explore_orchestrator import _evaluate_page_gate, _parse_html, links_kept_behind_gate, rank_page_links

        url = "https://filecrypt.cc/Container/A1DB8C2A67.html"

        def favours_adverts(params):
            first = next((i for i, l in enumerate(params["links"]) if l["text"].endswith(("Premium", "AllHosters"))), None)
            return {"first": first, "lead": 0.87, "clear": first is not None, "is_file": False, "download_word": True}

        def page(advert: str, form: str = "") -> str:
            return self._FILECRYPT_GATE_HTML.replace("</body>", f"<a href='/Link/EA7DB8719F.html'>{advert}</a>{form}</body>")

        def gate(html: str):
            return _evaluate_page_gate(_parse_html(html, url), html, url, 200, used_headless=True, static_signals=[])[0]

        real = explore_likely.star_likely
        with patch("engine.explore_orchestrator.star_likely",
                   side_effect=lambda items, here, **kw: real(items, here, favours_adverts, **kw)):
            for advert in ("All hosters. One price. Get Premium", "Get AllHosters"):
                with self.subTest(advert):
                    html = page(advert)
                    self.assertEqual(gate(html), "captcha_gate")
                    self.assertEqual(links_kept_behind_gate(_parse_html(html, url), html, url), [])
            premium = page("All hosters. One price. Get Premium")
            items, _ = rank_page_links(_parse_html(premium, url), premium, url, contextual=True)
            self.assertFalse(any(item.is_best for item in items if "Premium" in item.text))

            # A contact form protected by a CAPTCHA does not turn an ordinary page into a gate.
            ordinary = ("<html><head><title>My app</title></head><body><main><a href='/get'>Get AllHosters</a>"
                        "<a href='/about'>About</a><a href='/blog'>Blog</a></main><form method='POST' action='/contact'>"
                        "<input name='email'><div class='g-recaptcha'></div><input type='hidden' name='g-recaptcha-response'>"
                        "<button type='submit'>Send message</button></form></body></html>")
            self.assertIsNone(gate(ordinary))

    def test_orchestrator_reports_gated_captcha_on_200_security_check_with_many_links(self) -> None:
        from unittest.mock import MagicMock, patch
        from engine.explore_orchestrator import orchestrate_explore
        from engine.host_capability import host_capability_cache

        url = "https://filecrypt.cc/Container/A1DB8C2A67.html"
        host_capability_cache.clear()
        solver = MagicMock()
        solver.render_page_sync.return_value = {
            "html": self._FILECRYPT_GATE_HTML,
            "status": 200,
            "headers": {"Content-Type": "text/html"},
            "final_url": url,
            "title": "Filecrypt",
            "engine": "clearcote",
        }
        with patch("engine.explore_orchestrator.route_http.urlopen", side_effect=ConnectionError("closed")):
            res = orchestrate_explore(url, solver_daemon=solver)

        self.assertTrue(res["gated"])
        self.assertTrue(res["terminal"])
        self.assertEqual(res["gate_type"], "captcha_gate")
        self.assertEqual(res["outcome"], "gated_captcha")
        self.assertEqual(res["elements"], [])

    def test_incidental_captcha_does_not_block_real_download_page(self) -> None:
        from engine.explore_orchestrator import _evaluate_page_gate, _parse_html

        url = "https://example.org/release/game"
        html = (
            "<html><head><title>Example Game</title></head><body>"
            "<main>"
            "<a href='https://fuckingfast.co/abc#Example_Game.part01.rar'>Example_Game.part01.rar</a>"
            "<a href='https://fuckingfast.co/def#Example_Game.part02.rar'>Example_Game.part02.rar</a>"
            "<a href='https://example.org/about'>About</a>"
            "<a href='https://example.org/faq'>FAQ</a>"
            "</main>"
            "<form method='POST' action='/comment'>"
            "<input type='hidden' name='g-recaptcha-response' value=''>"
            "</form>"
            "</body></html>"
        )
        cleaner = _parse_html(html, url)
        gate_type, _ = _evaluate_page_gate(
            cleaner, html, url, 200, used_headless=True, static_signals=["captcha_gate"]
        )
        self.assertIsNone(gate_type)


class MirrorButtonRankingTests(unittest.TestCase):
    def test_mirror_and_bracketed_transfer_buttons_outrank_menu_chrome(self) -> None:
        from engine.explore_orchestrator import rank_page_links

        url = "https://nexdrive.beer/genxfm784776526292/"
        html = (
            "<html><head><title>Example Release 720p [1.3GB]</title></head><body>"
            "<nav><button>Menu</button></nav>"
            "<main>"
            "<a href='https://nexdrive.beer/category/uncategorized/'>Uncategorized</a>"
            "<article>"
            "<a href='https://vglist.cv/'>VgList.cv</a>"
            "<button class='btn btn-sm btn-outline'>⚡ V-Cloud [Resumable]</button>"
            "<a href='https://vcloud.my/abc123'>⚡ V-Cloud [Resumable]</a>"
            "<button class='btn btn-sm btn-outline'>⚡ V-Drive [Multi]</button>"
            "<a href='https://one.vegadrive.app/xyz'>⚡ V-Drive [Multi]</a>"
            "<button class='btn btn-sm btn-outline'>⚡ Filepress [G-Drive]</button>"
            "<a href='https://filebee.live/def456'>⚡ Filepress [G-Drive]</a>"
            "<a href='https://example.net/premium'>Upgrade to Premium [Fast]</a>"
            "<a href='https://t.me/example'>Follow us on Telegram [Mirror]</a>"
            "</article></main></body></html>"
        )
        cleaner = DomCleaner(base_url=url)
        cleaner.feed(html)
        cleaner.close()

        for use_rust in (False, True):
            with self.subTest(use_rust=use_rust):
                if use_rust:
                    items, _ = rank_page_links(cleaner, html, url, contextual=True)
                else:
                    items = ElementScorer.score_all(cleaner.elements, source_url=url, page_title=cleaner.page_title or "", use_rust=False)
                mirrors = [e for e in items if any(k in e.text for k in ("V-Cloud", "V-Drive", "Filepress"))]
                self.assertEqual(len(mirrors), 6)
                anchor_mirrors = [m for m in mirrors if m.tag == "a"]
                self.assertEqual(len(anchor_mirrors), 3)
                for m in anchor_mirrors:
                    self.assertGreaterEqual(m.score, 50, m)
                    self.assertIn(m.category, {"candidate", "high_utility"})
                menu = next(e for e in items if e.text == "Menu")
                uncat = next(e for e in items if e.text == "Uncategorized")
                vglist = next(e for e in items if e.text == "VgList.cv")
                self.assertLessEqual(menu.score, 20)
                self.assertLessEqual(uncat.score, 20)
                self.assertLessEqual(vglist.score, 20)
                upsell = next(e for e in items if "Premium" in e.text)
                social = next(e for e in items if "Telegram" in e.text)
                self.assertLessEqual(upsell.score, 20)
                self.assertLessEqual(social.score, 20)
                self.assertGreater(min(m.score for m in anchor_mirrors), menu.score)
                self.assertNotEqual(items[0].text, "Menu")


class CloudflareUtilityLinkTests(unittest.TestCase):
    def test_email_protection_and_dash_cloudflare_are_demoted_and_unfollowable(self) -> None:
        from unittest.mock import MagicMock
        from engine.explore_orchestrator import orchestrate_explore, rank_page_links

        url = "https://ddlbase.example/movie-release"
        html = (
            "<html><head><title>Example Movie</title></head><body>"
            "<main>"
            "<a href='https://ddlbase.example/cdn-cgi/l/email-protection'>[email&#160;protected]</a>"
            "<a href='https://dash.cloudflare.com/sign-up?utm_source=email_protection'>Cloudflare</a>"
            "<a href='https://example.org/cdn-cgi/trace'>Trace</a>"
            "<a href='https://fuckingfast.co/xyz#Movie.mkv'>Download Movie.mkv</a>"
            "</main></body></html>"
        )
        cleaner = DomCleaner(base_url=url)
        cleaner.feed(html)
        cleaner.close()

        for use_rust in (False, True):
            with self.subTest(use_rust=use_rust):
                items = (
                    rank_page_links(cleaner, html, url, contextual=True)[0]
                    if use_rust
                    else ElementScorer.score_all(cleaner.elements, source_url=url, page_title="Example Movie", use_rust=False)
                )
                cf_items = [
                    e for e in items
                    if "/cdn-cgi/" in e.target_url or "dash.cloudflare.com" in e.target_url
                ]
                self.assertEqual(len(cf_items), 3)
                for cf in cf_items:
                    self.assertEqual(cf.score, 0)
                    self.assertEqual(cf.category, "secondary")
                    self.assertEqual(cf.payload_role, "other")
                    self.assertTrue(cf.is_chrome)
                    self.assertFalse(cf.is_best)
                    self.assertFalse(cf.followable)

        solver = MagicMock()
        res = orchestrate_explore("https://ddlbase.example/cdn-cgi/l/email-protection", solver_daemon=solver)
        solver.render_page_sync.assert_not_called()
        self.assertTrue(res["terminal"])
        self.assertEqual(res["outcome"], "no_assets")
        self.assertEqual(res["elements"], [])


class RankedDiagnosticsTests(unittest.TestCase):
    def test_ranked_diagnostics_redacts_queries_and_summarizes_stripped_and_aside(self) -> None:
        from engine.dom_cleaner import CleanedElement
        from engine.explore_orchestrator import _ranked_diagnostics, rank_page_links

        url = "https://example.test/post/42/movie"
        html = (
            "<html><head><title>Movie</title></head><body>"
            "<main><button id='unlock-btn' class='btn primary'>Unlock Links</button>"
            "<a href='https://example.test/go/1?token=SECRET'>Continue</a></main>"
            "<aside><a href='https://example.test/post/99/other?ref=SECRET'>Related Post</a></aside>"
            "<p>Mirrors on RapidGator and 1fichier available after check</p>"
            "</body></html>"
        )
        cleaner = DomCleaner(base_url=url)
        cleaner.feed(html)
        cleaner.close()
        cleaner.stripped_ads.append(
            CleanedElement(
                tag="a",
                text="Filtered Link",
                target_url="https://rapidgator.net/file/abc?sig=SECRET",
                is_ad=True,
                filter_reason="filter_list",
            )
        )
        items, _ = rank_page_links(cleaner, html, url, contextual=True)
        diag = _ranked_diagnostics(cleaner, items, html, url)

        serialized = str(diag)
        self.assertNotIn("SECRET", serialized)
        self.assertEqual(diag["ads_stripped"], 1)
        self.assertEqual(diag["stripped_by_reason"], {"filter_list": 1})
        self.assertEqual(diag["stripped_samples"][0]["host"], "rapidgator.net")
        self.assertEqual(diag["stripped_samples"][0]["path"], "/file/abc")
        self.assertTrue(
            any(it["text"] == "Unlock Links" for it in diag["non_chrome_other_items"])
            or any(it.text == "Unlock Links" and it.category == "high_utility" for it in items)
        )
        self.assertEqual(diag["aside_host_samples"], [{"text": "Related Post", "path": "/post/99/other"}])
        self.assertEqual(diag["plain_hoster_mentions"], ["1fichier", "rapidgator"])
        self.assertFalse(diag["has_cfemail"])


class InteractiveJsAnchorTests(unittest.TestCase):
    def test_hrefless_js_download_anchor_is_extracted_followable_and_outranks_screenshots(self) -> None:
        from engine.button_follower import _match_hint, pick
        from engine.explore_orchestrator import rank_page_links

        url = "https://ddlbase.example/post/10654/Buffalo-66"
        html = (
            "<html><head><title>Buffalo 66</title></head><body>"
            "<div class='movies_block'>"
            "<a href='https://images.static-bluray.com/cover.jpg'>Cover</a>"
            "<a href='https://img12.pixhost.cc/shot1.png'>Screenshot</a>"
            "<span class='mirror'>Mirror 1:</span>"
            "<p class='download_link'><a class='boolk' id='link1' ddllk='BQ0nFRBISltSR0cUVzoKTBgELl4=' target='_blank'>Link 1</a></p>"
            "</div></body></html>"
        )
        for use_rust in (False, True):
            with self.subTest(use_rust=use_rust):
                cleaner = DomCleaner(base_url=url, use_rust=use_rust)
                cleaner.feed(html)
                cleaner.close()
                items = (
                    rank_page_links(cleaner, html, url, contextual=True)[0]
                    if use_rust
                    else ElementScorer.score_all(cleaner.elements, source_url=url, page_title="Buffalo 66", use_rust=False)
                )
                link1 = next((e for e in items if e.element_id == "link1"), None)
                self.assertIsNotNone(link1, "href-less JS anchor with target=_blank/custom attr must be extracted")
                assert link1 is not None
                self.assertTrue(link1.followable)
                self.assertFalse(link1.is_chrome)
                self.assertEqual(link1.category, "candidate")
                self.assertGreaterEqual(link1.score, 50)
                cover = next(e for e in items if e.text == "Cover")
                self.assertGreater(link1.score, cover.score)

        cands = [
            {"index": 0, "tag": "a", "text": "Cover", "href": "https://images.static-bluray.com/cover.jpg", "id": "", "classes": [], "disabled": False, "visible": True, "area": 8000},
            {"index": 1, "tag": "a", "text": "Link 1", "href": "", "id": "link1", "classes": ["boolk"], "disabled": False, "visible": True, "area": 1200},
        ]
        picked, _ = pick(cands, url, set(), set())
        self.assertIsNotNone(picked)
        self.assertEqual(picked["id"], "link1")
        matched = _match_hint(cands, {"element_id": "link1", "text": "Link 1", "tag": "a", "classes": ["boolk"]}, set(), set())
        self.assertIsNotNone(matched)
        self.assertEqual(matched["id"], "link1")


if __name__ == "__main__":
    unittest.main()

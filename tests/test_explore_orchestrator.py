"""Fast offline unit tests for Explore orchestrator, followable qualification, and auth."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from engine.dom_cleaner import DomCleaner
from engine.element_scorer import ElementScorer, qualify_followable
from engine.explore_auth import ExploreAuth, resolve_effective_auth
from engine.explore_orchestrator import detect_access_gate, detect_bot_protection, orchestrate_explore, strip_tracking_params
from engine.host_capability import host_capability_cache
from engine.models import ResolvedItem


class _FakeHTTPResponse:
    def __init__(self, body: str, status: int = 200, headers: dict[str, str] | None = None):
        self._body = body.encode("utf-8")
        self.status = status
        self.headers = headers or {"Content-Type": "text/html; charset=utf-8"}

    def read(self, _limit: int = -1) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestFollowableQualification(unittest.TestCase):
    def test_schemes_and_buttons(self) -> None:
        self.assertEqual(qualify_followable("a", "https://example.com/file"), (True, None))
        self.assertEqual(qualify_followable("a", "http://example.com/page"), (True, None))
        self.assertEqual(qualify_followable("button", "")[0], True)
        self.assertEqual(qualify_followable("form", "")[0], True)

        for bad in ("javascript:void(0)", "JAVASCRIPT:alert(1)", "mailto:a@b.com", "tel:+12345", "data:text/plain,hi", ""):
            ok, reason = qualify_followable("a", bad)
            self.assertFalse(ok, f"Expected unfollowable for {bad!r}")
            self.assertTrue(reason)

        ok, reason = qualify_followable("a", "https://example.com/post#comments", source_url="https://example.com/post")
        self.assertFalse(ok)
        self.assertIn("current page", reason or "")


class TestBotProtectionDetection(unittest.TestCase):
    def test_cloudflare_and_spa_signals(self) -> None:
        cf_html = "<html><title>Just a moment...</title><body><div class='cf-turnstile'></div></body></html>"
        cleaner = DomCleaner(base_url="https://protected.example")
        cleaner.feed(cf_html)
        signals = detect_bot_protection(403, {"cf-mitigated": "challenge"}, cf_html, cleaner)
        self.assertIn("http_403", signals)
        self.assertIn("cf_mitigated_header", signals)
        self.assertIn("cloudflare_challenge", signals)

        spa_html = '<html><body><div id="root"></div><script src="/app.js"></script></body></html>'
        spa_cleaner = DomCleaner(base_url="https://spa.example")
        spa_cleaner.feed(spa_html)
        spa_signals = detect_bot_protection(200, {}, spa_html, spa_cleaner)
        self.assertIn("spa_empty_shell", spa_signals)

        clean_html = '<html><body><a href="https://cdn.example/archive.zip">Download archive.zip (42 MB)</a></body></html>'
        clean_cleaner = DomCleaner(base_url="https://clean.example")
        clean_cleaner.feed(clean_html)
        self.assertEqual(detect_bot_protection(200, {}, clean_html, clean_cleaner), [])


class TestExploreOrchestrator(unittest.TestCase):
    def setUp(self) -> None:
        host_capability_cache.clear()

    def test_mirror_rows_keep_shared_intermediary_and_missing_parts(self):
        rows = []
        for index, count in enumerate([5, 5, 5, 1, 1, 1]):
            links = []
            for n in range(1, 6):
                href = f"/gate/{index}/{n}" if index < 4 else f"/shared/{n}"
                links.append(f'<a href="{href}">Part {n}</a>' if n <= count else f'Part {n}')
            rows.append(f"<p><b>Link Host{index}:</b><br>" + " – ".join(links) + "</p>")
        body = "<title>Sample release</title><article>" + "".join(rows) + "</article>"
        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(body)):
            result = orchestrate_explore("https://example.test/post")
        parts = [item for item in result["elements"] if item["multipart_format"] == "linked_parts"]
        self.assertEqual(len(parts), 18)
        self.assertEqual(len({item["id"] for item in parts}), 18)
        self.assertEqual({item["multipart_total"] for item in parts}, {5})
        self.assertEqual([item["multipart_part"] for item in parts if item["is_best"]], list(range(1, 6)))
        self.assertEqual({item["mirror_host"] for item in parts}, {f"Host{i}" for i in range(6)})
        self.assertTrue(all(item["file_kind"] == "other" and item["followable"] for item in parts))

    def test_publisher_numbering_restarts_at_each_release(self):
        body = "<title>Releases</title><article>" + "".join(
            f"<p>{name}</p><p>Download Link</p><p>1 : https://go*test/{name}</p>"
            for name in ("Full", "Update")
        ) + "<p>replace * (stars) with . (dot)</p></article>"
        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(body)):
            result = orchestrate_explore("https://example.test/post")
        self.assertEqual([(i["group_path"], i["target_url"]) for i in result["elements"]
                          if i["multipart_format"] == "declared_text_link"],
                         [(["Full"], "https://go.test/Full"), (["Update"], "https://go.test/Update")])

    def test_tier0_plugin_fast_path(self) -> None:
        plugins = MagicMock()
        plugins.provider_for.return_value = "gofile"
        plugins.resolve.return_value = [
            ResolvedItem(provider="gofile", source_url="https://gofile.io/d/abc", direct_url="https://srv.gofile.io/f.zip", display_name="pack.zip", size=1048576)
        ]
        res = orchestrate_explore("https://gofile.io/d/abc", plugins=plugins)
        self.assertEqual(res["tier_used"], "plugin:gofile")
        self.assertEqual(res["total_elements"], 1)
        self.assertEqual(res["elements"][0]["filename_hint"], "pack.zip")
        self.assertFalse(res["terminal"])

    def test_tier1_media_extractor_fast_path(self) -> None:
        media = MagicMock()
        media.available = True
        media.can_handle.return_value = True
        media.extract.return_value = {
            "title": "Sample Video",
            "resolved_item": ResolvedItem(provider="media", source_url="https://youtu.be/xyz", direct_url="https://cdn/v.mp4", display_name="Sample Video.mp4", metadata={"extractor": "youtube"}),
            "formats": [
                {"format_id": "22", "ext": "mp4", "url": "https://cdn/720.mp4", "height": 720, "resolution": "720p", "filesize": 5_000_000, "is_video": True, "is_audio": True, "protocol": "https"},
                {"format_id": "140", "ext": "m4a", "url": "https://cdn/audio.m4a", "height": None, "resolution": "audio only", "filesize": 1_000_000, "is_video": False, "is_audio": True, "protocol": "https"},
            ],
        }
        res = orchestrate_explore("https://youtu.be/xyz", media_extractor=media)
        self.assertEqual(res["tier_used"], "media")
        self.assertEqual(res["total_elements"], 2)
        self.assertEqual(res["elements"][0]["format_id"], "22")
        self.assertFalse(res["elements"][0]["followable"])

    def test_tier2_to_tier3_clearcote_escalation(self) -> None:
        cf_html = "<html><title>Just a moment...</title><body>Checking your browser before accessing</body></html>"
        rendered_html = '<html><title>Real Page</title><body><a href="https://files.example/game.iso">Download game.iso</a></body></html>'
        solver = MagicMock()
        solver.render_page_sync.return_value = {"html": rendered_html, "final_url": "https://site.example/dl", "title": "Real Page", "engine": "clearcote"}

        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(cf_html, status=200)):
            res = orchestrate_explore("https://site.example/dl", solver_daemon=solver)

        solver.render_page_sync.assert_called_once()
        self.assertTrue(res["used_headless"])
        self.assertEqual(res["tier_used"], "clearcote:clearcote")
        self.assertIn("cloudflare_challenge", res["bot_signals"])
        self.assertEqual(res["total_elements"], 1)

    def test_terminal_page_detection(self) -> None:
        dead_html = '<html><title>Empty</title><body><a href="javascript:void(0)">Dead</a></body></html>'
        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(dead_html)):
            res = orchestrate_explore("https://dead.example/end", solver_daemon=None)
        self.assertTrue(res["terminal"])
        self.assertTrue(res["terminal_reason"])

    def test_verification_prompt_with_links_escalates_before_manual_handoff(self) -> None:
        html = "<title>Prove your humanity</title><a href='/help'>Help</a>"
        solver = MagicMock()
        solver.render_page_sync.side_effect = RuntimeError("browser unavailable")
        fallback = MagicMock()
        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(html)):
            result = orchestrate_explore("https://site.example/page", solver_daemon=solver, flaresolverr=fallback)
        self.assertEqual(solver.render_page_sync.call_count, 2)
        fallback.is_available.assert_not_called()
        self.assertEqual(result["gate_type"], "captcha_gate")

    def test_empty_forbidden_response_can_go_to_manual_verification(self) -> None:
        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse("", status=403)):
            result = orchestrate_explore("https://site.example/page")
        self.assertTrue(result["gated"])
        self.assertEqual(result["elements"], [])

    def test_self_submitting_interstitial_never_becomes_a_followable_result(self) -> None:
        url = "https://site.example/post"
        html = "<form method='post'></form><script>document.forms[0].submit()</script>"
        for outcome in ("unavailable", "failed", "missing_driver", "still_gated", "post"):
            with self.subTest(outcome=outcome):
                host_capability_cache.clear()
                solver = None if outcome == "unavailable" else MagicMock()
                if outcome == "failed":
                    solver.render_page_sync.side_effect = RuntimeError("browser unavailable")
                elif outcome == "missing_driver":
                    solver.render_page_sync.side_effect = ModuleNotFoundError(name="patchright")
                elif solver is not None:
                    rendered = html if outcome == "still_gated" else "<a href='/file.zip'>Download</a>"
                    solver.render_page_sync.return_value = {"html": rendered, "final_url": url}
                with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(html)):
                    result = orchestrate_explore(url, solver_daemon=solver)
                if solver is not None:
                    expected_calls = 1 if outcome in ("post", "missing_driver") else 2
                    self.assertEqual(solver.render_page_sync.call_count, expected_calls)
                self.assertEqual(result["used_headless"], outcome in ("still_gated", "post"))
                self.assertEqual(result["terminal"], outcome != "post")
                if outcome != "post":
                    self.assertEqual(result["gate_type"], "verification_gate")
                    self.assertEqual(result["elements"], [])
                if outcome == "missing_driver":
                    self.assertIn("Patchright driver is missing", result["terminal_reason"])

    def test_ordinary_forms_remain_available(self) -> None:
        for html in (
            "<form method='post'></form>",
            "<form action='/download'></form><script>document.forms[0].submit()</script>",
        ):
            with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(html)):
                result = orchestrate_explore("https://site.example/post")
            self.assertFalse(result["terminal"])
            self.assertEqual(result["total_elements"], 1)

    def test_post_render_captcha_gate_returns_clean_notice(self) -> None:
        gate_html = (
            "<html><title>Reddit - Prove your humanity</title>"
            "<body><a href='https://www.reddit.com/help/privacypolicy'>Privacy Policy</a></body></html>"
        )
        solver = MagicMock()
        solver.render_page_sync.return_value = {"html": gate_html, "final_url": "https://www.reddit.com/r/foss/x", "title": "Reddit - Prove your humanity", "engine": "clearcote"}
        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(gate_html)):
            res = orchestrate_explore("https://www.reddit.com/r/foss/x", solver_daemon=solver)
        self.assertTrue(res.get("gated"))
        self.assertEqual(res.get("gate_type"), "captcha_gate")
        self.assertEqual(res["elements"], [])
        self.assertIn("human verification", (res.get("terminal_reason") or "").lower())

    def test_tracking_param_cleanup_and_embedded_media(self) -> None:
        cleaned = strip_tracking_params("https://www.youtube.com/watch?v=abc&utm_source=x&fbclid=123&si=999")
        self.assertEqual(cleaned, "https://www.youtube.com/watch?v=abc")

        html = (
            "<html><body>"
            '<img src="https://i.redd.it/sample_post.png" alt="Demo screenshot" width="1200" height="800"/>'
            '<img src="https://example.com/avatar.png" width="32" height="32"/>'
            '<img src="data:image/svg+xml;base64,AAAA"/>'
            '<video><source src="https://cdn.example/clip.mp4" type="video/mp4"/></video>'
            "</body></html>"
        )
        cleaner = DomCleaner(base_url="https://example.com/post")
        cleaner.feed(html)
        urls = [e.target_url for e in cleaner.elements]
        self.assertIn("https://i.redd.it/sample_post.png", urls)
        self.assertIn("https://cdn.example/clip.mp4", urls)
        self.assertNotIn("https://example.com/avatar.png", urls)
        self.assertEqual(len(urls), 2)


class TestExploreAuth(unittest.TestCase):
    def test_basic_and_cookie_formats(self) -> None:
        auth = ExploreAuth(username="alice", password="secret", cookies="Cookie: sid=abc; theme=dark")
        hdrs = auth.http_headers("https://example.com/private")
        self.assertTrue(hdrs["Authorization"].startswith("Basic "))
        self.assertIn("sid=abc", hdrs["Cookie"])
        self.assertIn("theme=dark", hdrs["Cookie"])
        self.assertEqual(auth.playwright_credentials(), {"username": "alice", "password": "secret"})

        netscape = "# Netscape HTTP Cookie File\n.example.com\tTRUE\t/\tTRUE\t0\tsession_id\txyz123\n"
        ns_auth = ExploreAuth(cookies=netscape)
        self.assertEqual(ns_auth.parse_cookies(), {"session_id": "xyz123"})

    def test_saved_secret_roundtrip(self) -> None:
        store: dict[str, dict[str, str]] = {}
        secrets = MagicMock()
        secrets.set_provider_secrets.side_effect = lambda k, v: store.__setitem__(k, dict(v))
        secrets.get_provider_secrets.side_effect = lambda k: store.get(k, {})

        resolve_effective_auth("https://www.example.com/x", {"username": "bob", "password": "pw", "save_for_domain": True}, secrets)
        loaded = resolve_effective_auth("https://example.com/y", None, secrets)
        self.assertEqual(loaded.username, "bob")
        self.assertEqual(loaded.password, "pw")


class TestExploreEdgeCaseHardening(unittest.TestCase):
    def test_layout_sidebar_wrapper_does_not_mark_main_downloads_as_chrome(self) -> None:
        html = (
            '<html><body class="page-has-sidebar"><div class="layout-with-sidebar">'
            '<main><a href="https://dl.example.org/app-v1.0.exe">Download Installer</a></main>'
            '<aside class="right-sidebar"><a href="https://dl.example.org/promo.zip">Promo</a></aside>'
            '</div></body></html>'
        )
        cleaner = DomCleaner(base_url="https://example.org/downloads")
        cleaner.feed(html)
        by_url = {e.target_url: e for e in cleaner.elements}
        self.assertEqual(by_url["https://dl.example.org/app-v1.0.exe"].dom_region, "main")
        self.assertEqual(by_url["https://dl.example.org/promo.zip"].dom_region, "aside")

    def test_github_non_download_paths_and_pixel_brand_do_not_outrank_real_download(self) -> None:
        html = (
            '<html><head><title>App Download</title></head><body><main>'
            '<a href="https://github.com/org/repo/issues">installer Github page</a>'
            '<a href="https://pixelart.example.org/">Pixel Art Showcase</a>'
            '<a href="https://example.org/ESG-2026.pdf">ESG</a>'
            '<a href="https://cdn.example.org/downloads/app-installer">Download the installer</a>'
            '</main></body></html>'
        )
        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(html)):
            res = orchestrate_explore("https://example.org/download")
        top = res["elements"][0]
        self.assertEqual(top["text"], "Download the installer")
        self.assertEqual(top["category"], "high_utility")
        by_url = {e["target_url"]: e for e in res["elements"]}
        self.assertNotEqual(by_url["https://pixelart.example.org/"]["host"], "pixeldrain.com")
        self.assertLess(by_url["https://github.com/org/repo/issues"]["score"], top["score"])
        self.assertLess(by_url["https://example.org/ESG-2026.pdf"]["score"], top["score"])

    def test_html_landing_page_not_misclassified_as_binary_while_php_query_file_is(self) -> None:
        html = (
            '<html><head><title>Mod</title></head><body><main>'
            '<a href="https://blog.example.org/2025/02/mod-final-exe.html">Old Blog Post</a>'
            '<a href="https://mirror.example.org/download.php?file=/releases/app-1.0.zip">AArch64</a>'
            '</main></body></html>'
        )
        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(html)):
            res = orchestrate_explore("https://example.org/post")
        by_url = {e["target_url"]: e for e in res["elements"]}
        self.assertEqual(by_url["https://blog.example.org/2025/02/mod-final-exe.html"]["file_kind"], "other")
        self.assertEqual(by_url["https://mirror.example.org/download.php?file=/releases/app-1.0.zip"]["category"], "high_utility")

    def test_interstitial_and_xfilesharing_post_form_are_high_utility(self) -> None:
        interstitial_html = (
            '<html><body><main>'
            '<img src="https://cdn.example.org/cover.webp" width="800" height="600"/>'
            '<a href="https://lootlinks.co/s?abc">Continue to external site</a>'
            '</main></body></html>'
        )
        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(interstitial_html)):
            res = orchestrate_explore("https://modsite.example.org/download/mirror/123-0")
        self.assertEqual(res["elements"][0]["text"], "Continue to external site")
        self.assertEqual(res["elements"][0]["category"], "high_utility")

        post_html = (
            '<html><body><main>'
            '<form method="POST" action="https://modsbase.com/abc123/pack.zip.html">'
            '<input type="hidden" name="op" value="download2"/>'
            '<input type="hidden" name="id" value="abc123"/>'
            '<input type="hidden" name="method_free" value="Free Download"/>'
            '<button type="submit">Create download link</button>'
            '</form></main></body></html>'
        )
        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(post_html)):
            res2 = orchestrate_explore("https://modsbase.com/abc123/pack.zip.html")
        form_elem = next(e for e in res2["elements"] if e["method"] == "POST")
        self.assertEqual(form_elem["category"], "high_utility")
        self.assertGreaterEqual(form_elem["score"], 80)

    def test_declared_text_links_group_multipart_and_outrank_blog_chrome(self) -> None:
        html = (
            '<html><head><title>Patch AIO</title></head><body><article>'
            '<a href="https://blog.example.org/2024/old-exe.html">Old Release</a>'
            '<img src="https://cdn.example.org/banner.png" width="900" height="500"/>'
            '<p>Full Pack V1</p><p>Download Link</p>'
            '<p>1 : https://ouo*io/part1</p>'
            '<p>2 : https://ouo*io/part2</p>'
            '<p>replace * (stars) with . (dot)</p>'
            '</article></body></html>'
        )
        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(html)):
            res = orchestrate_explore("https://blog.example.org/2025/patch.html")
        declared = [e for e in res["elements"] if e["multipart_format"] == "declared_text_link"]
        self.assertEqual(len(declared), 2)
        self.assertTrue(all(e["category"] == "high_utility" and e["is_multipart"] and e["multipart_total"] == 2 for e in declared))
        self.assertEqual(res["elements"][0]["multipart_format"], "declared_text_link")


    def test_base_href_svg_title_main_landmark_and_title_url_extraction(self) -> None:
        html = (
            '<html><head><base href="https://example.org/"><title>7-Zip Official</title></head>'
            '<body><svg><title>Star</title></svg>'
            '<main id="main-content" class="layout__main--ads">'
            '<a href="mg/get/7_zip,1.html">Download Now</a>'
            '<a class="cursor-pointer" title="External Download - https://modsfire.com/abc123">Modsfire</a>'
            '<a href="https://modsfire.com/premium">Upgrade to Premium for one-click download</a>'
            '<a href="https://example.org/fr/download" hreflang="fr">Télécharger</a>'
            '</main></body></html>'
        )
        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(html)):
            res = orchestrate_explore("https://example.org/files/details/7_zip.html")
        self.assertEqual(res["title"], "7-Zip Official")
        by_url = {e["target_url"]: e for e in res["elements"]}
        self.assertIn("https://example.org/mg/get/7_zip,1.html", by_url)
        self.assertIn("https://modsfire.com/abc123", by_url)
        self.assertLess(by_url["https://modsfire.com/premium"]["score"], by_url["https://modsfire.com/abc123"]["score"])
        self.assertLess(by_url["https://example.org/fr/download"]["score"], by_url["https://example.org/mg/get/7_zip,1.html"]["score"])

    def test_resolve_beats_blob_and_non_download_forms_penalized(self) -> None:
        html = (
            '<html><head><title>Model Repo</title></head><body><main>'
            '<a href="https://huggingface.co/org/model/blob/main/weights.bin">weights.bin</a>'
            '<a download href="https://huggingface.co/org/model/resolve/main/weights.bin?download=true">Download</a>'
            '<form method="POST" action="https://github.com/org/repo/reactions"><input type="hidden" name="x" value="1"/><button type="submit">All reactions</button></form>'
            '</main></body></html>'
        )
        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(html)):
            res = orchestrate_explore("https://huggingface.co/org/model/tree/main")
        by_url = {e["target_url"]: e for e in res["elements"]}
        self.assertGreater(
            by_url["https://huggingface.co/org/model/resolve/main/weights.bin?download=true"]["score"],
            by_url["https://huggingface.co/org/model/blob/main/weights.bin"]["score"],
        )
        self.assertLess(by_url["https://github.com/org/repo/reactions"]["score"], 40)


    def test_js_download_card_signals_escalation_and_include_fragment_hydrates(self) -> None:
        from engine.explore_orchestrator import detect_bot_protection
        js_card_html = (
            '<html><body><nav><a href="/home">Home</a></nav>'
            '<main><div class="download-card"><noscript>Javascript required</noscript>'
            '<button>Download</button></div></main></body></html>'
        )
        cleaner = DomCleaner(base_url="https://example.org/mod/1")
        cleaner.feed(js_card_html)
        sigs = detect_bot_protection(200, {}, js_card_html, cleaner)
        self.assertIn("js_download_card", sigs)

        gh_html = (
            '<html><head><title>Release v1.0</title></head><body><main>'
            '<include-fragment src="/org/repo/releases/expanded_assets/v1.0"></include-fragment>'
            '</main></body></html>'
        )
        frag_html = '<ul><li><a href="/org/repo/releases/download/v1.0/app-1.0-x64.exe">app-1.0-x64.exe</a></li></ul>'
        responses = [_FakeHTTPResponse(gh_html), _FakeHTTPResponse(frag_html)]
        with patch("engine.explore_orchestrator.route_http.urlopen", side_effect=responses):
            res = orchestrate_explore("https://github.com/org/repo/releases/tag/v1.0")
        urls = [e["target_url"] for e in res["elements"]]
        self.assertIn("https://github.com/org/repo/releases/download/v1.0/app-1.0-x64.exe", urls)

    def test_cross_locale_path_demotion_and_x64_latest_tiebreak(self) -> None:
        html = (
            '<html><head><title>App 1.0</title></head><body><main>'
            '<a href="https://example.org/fr/download/7_zip_64bit-40738/">Télécharger App</a>'
            '<a href="https://example.org/jp/download/7_zip_64bit-40738/">ダウンロード App</a>'
            '<a href="https://example.org/download/app/">I want to report this software because: Download broken</a>'
            '<a href="https://dl.example.org/app-1.0-arm64.exe">App 1.0 ARM64</a>'
            '<a href="https://dl.example.org/app-1.0-x86_64.exe.sig">app-1.0-x86_64.exe.sig</a>'
            '<a href="https://dl.example.org/app-1.0-x86_64.exe">App 1.0 x86_64</a>'
            '</main></body></html>'
        )
        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(html)):
            res = orchestrate_explore("https://example.org/download/app/")
        by_url = {e["target_url"]: e for e in res["elements"]}
        self.assertLess(by_url["https://example.org/fr/download/7_zip_64bit-40738/"]["score"], 40)
        self.assertLess(by_url["https://example.org/jp/download/7_zip_64bit-40738/"]["score"], 40)
        self.assertLess(by_url["https://dl.example.org/app-1.0-x86_64.exe.sig"]["score"], 40)
        self.assertEqual(by_url["https://dl.example.org/app-1.0-x86_64.exe.sig"]["file_kind"], "checksums")
        self.assertEqual(res["elements"][0]["target_url"], "https://dl.example.org/app-1.0-x86_64.exe")

    def test_mega_single_file_without_h_key_does_not_crash(self) -> None:
        from engine.providers.mega import MegaProvider

        url = "https://mega.nz/file/ibxlCJpa#er3rbgn44SixEGSebgCYVWOusWnF0KCmpbDS-S4_0mw"
        fake_resp = [{"s": 465213440, "at": "", "g": "https://gfs270n1.userstorage.mega.co.nz/dl/abc"}]
        with patch.object(MegaProvider, "_api", return_value=fake_resp):
            items = MegaProvider.resolve(url)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].source_url, url)
        self.assertEqual(items[0].size, 465213440)
        self.assertEqual(items[0].postprocess.get("type"), "mega-ctr")

    def test_tier0_plugin_preserves_canonical_source_url(self) -> None:
        from engine.models import ResolvedItem

        src = "https://www.mediafire.com/file/3rhfb8mgax3yfd5/game.rar/file"
        cdn = "https://download1514.mediafire.com/token/3rhfb8mgax3yfd5/game.rar"

        class _FakePlugins:
            def provider_for(self, _url: str) -> str:
                return "mediafire"

            def resolve(self, _url: str) -> list[ResolvedItem]:
                return [ResolvedItem(provider="mediafire", source_url=src, display_name="game.rar",
                                     relative_path="game.rar", size=123456, direct_url=cdn)]

        res = orchestrate_explore(src, plugins=_FakePlugins())
        self.assertEqual(res["tier_used"], "plugin:mediafire")
        self.assertEqual(res["elements"][0]["target_url"], src)
        self.assertEqual(res["elements"][0]["host"], "mediafire.com")

    def test_mediafire_direct_cdn_url_bypasses_html_scrape(self) -> None:
        from engine.providers.hosted import MediaFireProvider

        cdn = "https://download1514.mediafire.com/tok/3rhfb8mgax3yfd5/%5BRyuugames%5D+RY-2451640_V1.05.rar"
        with patch("engine.providers.hosted._fetch", side_effect=AssertionError("must not scrape CDN binary")):
            items = MediaFireProvider.resolve(cdn)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].direct_url, cdn)
        self.assertEqual(items[0].display_name, "[Ryuugames] RY-2451640_V1.05.rar")

    def test_shortlink_resolver_reuses_cached_clearance_user_agent(self) -> None:
        import asyncio
        from engine import http_client
        from engine.shortlink_resolver import RecursiveShortlinkResolver

        seen_headers: dict[str, str] = {}

        class _FakeResp:
            status = 200
            headers = {"Content-Type": "text/html"}
            def geturl(self) -> str:
                return "https://www.ryuugames.com/processing/"
            def read(self, _n: int = -1) -> bytes:
                return b"<html></html>"

        def _fake_request(**kwargs):
            seen_headers.update(kwargs.get("headers") or {})
            return _FakeResp()

        custom_ua = "Mozilla/5.0 Clearcote/999"
        http_client.clearance_cache.set_clearance("www.ryuugames.com", {"cf_clearance": "ok"}, custom_ua)
        try:
            resolver = RecursiveShortlinkResolver()
            with patch("engine.http_client.request", side_effect=_fake_request):
                asyncio.run(resolver._fetch("https://www.ryuugames.com/processing/", method="POST", post_data={"a": "1"}))
            self.assertEqual(seen_headers.get("User-Agent"), custom_ua)
        finally:
            http_client.clearance_cache.set_clearance("www.ryuugames.com", {}, "", ttl=-1.0)

    def test_host_capability_not_cached_when_browser_adds_no_links(self) -> None:
        host_capability_cache.clear()
        html = (
            "<html><title>Game Page</title><body>"
            '<a href="https://cdn.example/pack.zip">Download pack.zip</a>'
            '<button class="download-btn" onclick="openDl()">Download</button>'
            "<script>function openDl() {}</script></body></html>"
        )
        solver = MagicMock()
        solver.render_page_sync.return_value = {
            "html": html,
            "status": 200,
            "headers": {"content-type": "text/html"},
            "final_url": "https://nogain.example/page",
            "engine": "clearcote",
            "cookies": {},
            "user_agent": "Mozilla/5.0",
        }
        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(html)), \
             patch("engine.explore_orchestrator.detect_bot_protection", return_value=["js_download_card"]):
            orchestrate_explore("https://nogain.example/page", solver_daemon=solver)
        self.assertIsNone(host_capability_cache.get("https://nogain.example/page"))

    def test_host_capability_cached_when_browser_adds_new_links(self) -> None:
        host_capability_cache.clear()
        static_html = "<html><title>Game Page</title><body><button>Show Mirrors</button></body></html>"
        browser_html = (
            "<html><title>Game Page</title><body>"
            '<a href="https://cdn.example/pack.zip">Download pack.zip (1.2 GB)</a>'
            "</body></html>"
        )
        solver = MagicMock()
        solver.render_page_sync.return_value = {
            "html": browser_html,
            "status": 200,
            "headers": {"content-type": "text/html"},
            "final_url": "https://withgain.example/page",
            "engine": "clearcote",
            "cookies": {},
            "user_agent": "Mozilla/5.0",
        }
        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(static_html)), \
             patch("engine.explore_orchestrator.detect_bot_protection", return_value=["js_download_card"]):
            orchestrate_explore("https://withgain.example/page", solver_daemon=solver)
        cap = host_capability_cache.get("https://withgain.example/page")
        self.assertIsNotNone(cap)
        self.assertTrue(cap.requires_headless)

    def test_wait_for_link_stability_returns_early_on_stable_dom(self) -> None:
        import asyncio
        from engine.late_content import wait_for_link_stability

        states = iter([
            {"ready": "loading", "sig": "1:0:2"},
            {"ready": "interactive", "sig": "5:2:10"},
            {"ready": "complete", "sig": "5:2:10"},
            {"ready": "complete", "sig": "5:2:10"},
        ])

        class _FakePage:
            async def evaluate(self, _script: str):
                return next(states, {"ready": "complete", "sig": "5:2:10"})

        waited = asyncio.run(wait_for_link_stability(_FakePage(), max_wait=2.0, quiet_seconds=0.04, poll=0.02))
        self.assertLess(waited, 0.5)

    def test_stage2_reranker_boosts_pressed_links_and_caches_recipe(self) -> None:
        from engine.element_scorer import MatrixElement
        from engine.explore_stage2 import rerank_with_pressed_outcomes, site_recipe_cache
        from types import SimpleNamespace

        site_recipe_cache.clear()
        e1 = MatrixElement(id="1", tag="a", text="Ad Button", target_url="https://ad.example/x", host="ad.example", score=72, category="utility", is_best=True)
        e2 = MatrixElement(id="2", tag="a", text="VikingFile Mirror", target_url="https://vikingfile.com/f/abc", host="vikingfile.com", score=65, category="utility", is_best=False)
        ch = SimpleNamespace(path=("Download", "Mirrors"), url="https://vikingfile.com/f/abc", host="vikingfile.com")
        out = rerank_with_pressed_outcomes([e1, e2], [ch], page_url="https://game.example/release")
        self.assertEqual(out[0].target_url, "https://vikingfile.com/f/abc")
        self.assertTrue(out[0].is_best)
        self.assertGreaterEqual(out[0].score, 88)
        rec = site_recipe_cache.get("https://game.example/release")
        self.assertIsNotNone(rec)
        self.assertIn(("Download", "Mirrors"), rec.paths)

    def test_dom_cleaner_skips_xenforo_author_moderator_heading(self) -> None:
        html = """
        <html><body>
          <article class="message">
            <div class="message-userDetails">
              <h4 class="message-name">Uploader</h4>
              <h5 class="userTitle">Moderator</h5>
            </div>
            <div class="message-body">
              <a href="https://usersdrive.com/sleeup596d7g.html">Show.S01E01.1080p.mkv</a>
            </div>
          </article>
        </body></html>
        """
        cleaner = DomCleaner(base_url="https://anime-sharing.com/threads/t.1/")
        cleaner.feed(html)
        ep = next(el for el in cleaner.elements if "usersdrive.com" in el.target_url)
        self.assertNotEqual(ep.section_heading.lower(), "moderator")

    def test_explore_features_v2_separates_episodes_from_theme_and_screenshots(self) -> None:
        from engine.explore_features_v2 import extract_v2_features

        cands = [
            {
                "url": f"https://usersdrive.com/abcde12345{i:02d}.html",
                "text": f"Miss.Caretaker.of.Sunohara-sou.S01E{i:02d}.1080p.BluRay.FLAC.x265.mkv",
                "filename_hint": f"Miss.Caretaker.of.Sunohara-sou.S01E{i:02d}.1080p.BluRay.FLAC.x265.mkv",
                "host": "usersdrive.com",
                "dom_region": "article",
                "section_heading": "",
            }
            for i in range(1, 13)
        ] + [
            {
                "url": "https://anime-sharing.com/styles/default/xenforo/add_to_home.mp4",
                "text": "add_to_home.mp4",
                "filename_hint": "add_to_home.mp4",
                "host": "anime-sharing.com",
                "dom_region": "",
                "section_heading": "",
            },
            {
                "url": "https://i.kek.sh/E7FfHBYu2om.jpg",
                "text": "E7FfHBYu2om.jpg",
                "filename_hint": "E7FfHBYu2om.jpg",
                "host": "i.kek.sh",
                "dom_region": "article",
                "section_heading": "Screenshots",
            },
        ]
        vecs = extract_v2_features(
            cands,
            page_title="[1080p] Sunohara-sou no Kanrinin-san [Bluray]",
            source_url="https://www.anime-sharing.com/threads/sunohara.2160324/",
        )
        ep = vecs[0]
        self.assertEqual(ep[0], 1.0)  # anchor_has_video_audio_ext
        self.assertEqual(ep[2], 0.0)  # has_image_ext
        self.assertEqual(ep[5], 1.0)  # anchor_url_ext_disagree
        self.assertAlmostEqual(ep[13], 1.0, places=5)  # sequence_completeness
        self.assertGreater(ep[12], 0.70)  # slot_entropy_norm
        self.assertEqual(ep[15], 0.0)  # is_site_theme_asset
        self.assertEqual(ep[17], 1.0)  # has_hoster_id_path
        self.assertEqual(vecs[12][15], 1.0)  # add_to_home.mp4 -> theme asset
        self.assertEqual(vecs[13][2], 1.0)  # screenshot -> image ext
        self.assertEqual(vecs[13][16], 1.0)  # screenshot -> negative section


class TestCascadePermanentGoneAndPostUnlock(unittest.TestCase):
    def _mock_http_error(self, code: int, reason: str, body: bytes = b"<html><body>Gone</body></html>"):
        import io
        import urllib.error
        return urllib.error.HTTPError("https://dead.example/item", code, reason, {}, io.BytesIO(body))

    def test_http_410_without_bot_signals_skips_browser_escalation(self) -> None:
        from unittest.mock import MagicMock, patch
        from engine.explore_orchestrator import orchestrate_explore

        solver = MagicMock()
        with patch("engine.route_http.urlopen", side_effect=self._mock_http_error(410, "Gone")):
            with self.assertRaises(RuntimeError) as ctx:
                orchestrate_explore("https://dead.example/item", solver_daemon=solver)
        self.assertIn("410", str(ctx.exception))
        solver.render_page_sync.assert_not_called()

    def test_http_403_cloudflare_challenge_still_escalates_to_browser(self) -> None:
        from unittest.mock import MagicMock, patch
        from engine.explore_orchestrator import orchestrate_explore

        solver = MagicMock()
        solver.render_page_sync.return_value = {
            "html": "<html><title>Real Page</title><body><a href='https://cdn.example/f.zip'>Download</a></body></html>",
            "final_url": "https://cf.example/item",
            "status": 200,
            "engine": "clearcote",
        }
        err = self._mock_http_error(403, "Forbidden", b"<html><title>Just a moment...</title>cf_chl_opt</html>")
        with patch("engine.route_http.urlopen", side_effect=err):
            res = orchestrate_explore("https://cf.example/item", solver_daemon=solver)
        solver.render_page_sync.assert_called_once()
        self.assertTrue(res["used_headless"])

    def test_lone_post_unlock_button_with_disabled_wait_skips_passive_render(self) -> None:
        from unittest.mock import MagicMock, patch
        from engine.explore_orchestrator import orchestrate_explore

        html = b"<html><body><form method='POST' action='/locked'><button disabled>Click to Unlock Links</button></form></body></html>"

        class _Resp:
            status = 200
            headers = {"Content-Type": "text/html; charset=utf-8"}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def geturl(self):
                return "https://post-unlock.example/locked"

            def read(self, _n=-1):
                return html

        solver = MagicMock()
        with patch("engine.route_http.urlopen", return_value=_Resp()):
            res = orchestrate_explore("https://post-unlock.example/locked", solver_daemon=solver)
        solver.render_page_sync.assert_not_called()
        self.assertFalse(res["used_headless"])
        self.assertTrue(any("Click to Unlock Links" in (e.get("text") or "") for e in res["elements"]))

    def test_js_countdown_unlock_still_escalates_to_browser(self) -> None:
        from unittest.mock import MagicMock, patch
        from engine.explore_orchestrator import orchestrate_explore

        html = b"<html><body><p>Please wait 5 seconds...</p><script>setTimeout(() => {}, 5000)</script><form method='POST' action='/locked'><button disabled>Click to Unlock Links</button></form></body></html>"

        class _Resp:
            status = 200
            headers = {"Content-Type": "text/html; charset=utf-8"}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def geturl(self):
                return "https://countdown-unlock.example/timer"

            def read(self, _n=-1):
                return html

        solver = MagicMock()
        solver.render_page_sync.return_value = {
            "html": "<html><body><a href='https://cdn.example/f.zip'>Download f.zip</a></body></html>",
            "final_url": "https://countdown-unlock.example/timer",
            "status": 200,
            "engine": "clearcote",
        }
        with patch("engine.route_http.urlopen", return_value=_Resp()):
            res = orchestrate_explore("https://countdown-unlock.example/timer", solver_daemon=solver)
        solver.render_page_sync.assert_called_once()
        self.assertTrue(res["used_headless"])

    def test_soft_404_with_real_links_is_not_aborted(self) -> None:
        from unittest.mock import MagicMock, patch
        from engine.explore_orchestrator import orchestrate_explore

        err = self._mock_http_error(
            404, "Not Found",
            b"<html><body><a href='https://cdn.example/game.zip'>Download game.zip</a></body></html>",
        )
        solver = MagicMock()
        with patch("engine.route_http.urlopen", side_effect=err):
            res = orchestrate_explore("https://soft404.example/item", solver_daemon=solver)
        self.assertTrue(any("game.zip" in (e.get("target_url") or "") for e in res["elements"]))

    def test_cloudflare_gate_tries_clearcote_solver_and_reuses_html_before_camoufox(self) -> None:
        from unittest.mock import MagicMock, patch
        from engine.explore_orchestrator import orchestrate_explore

        err = self._mock_http_error(403, "Forbidden", b"<html><title>Just a moment...</title>cf_chl_opt</html>")
        solver = MagicMock()
        solver.render_page_sync.return_value = {
            "html": "<html><title>Just a moment...</title>cf_chl_opt</html>",
            "final_url": "https://cf-reuse.example/item",
            "status": 403,
            "engine": "clearcote",
        }
        solver.solve_challenge_sync.return_value = {
            "success": True,
            "engine": "clearcote",
            "url": "https://cf-reuse.example/item",
            "html": "<html><title>Game.zip</title><body><a class='download-btn' hx-get='/item/download'>Download File 406.0MB</a></body></html>",
            "cookies": {"cf_clearance": "ok"},
        }
        with patch("engine.route_http.urlopen", side_effect=err):
            res = orchestrate_explore("https://cf-reuse.example/item", solver_daemon=solver, pass_check=True)
        # Clearcote render called once; solver solved and reused HTML -> Camoufox NEVER launched!
        self.assertEqual(solver.render_page_sync.call_count, 1)
        solver.solve_challenge_sync.assert_called_once()
        self.assertTrue(any(e.get("target_url") == "https://cf-reuse.example/item/download" for e in res["elements"]))
        # Successful solve must be remembered in host_capability_cache.
        from engine.host_capability import host_capability_cache
        cap = host_capability_cache.get("https://cf-reuse.example/item")
        self.assertIsNotNone(cap)
        self.assertTrue(cap.requires_headless)

    def test_failed_inline_solver_sets_verification_tried_preventing_double_solve(self) -> None:
        from unittest.mock import MagicMock, patch
        from engine.explore_orchestrator import orchestrate_explore

        err = self._mock_http_error(403, "Forbidden", b"<html><title>Just a moment...</title>cf_chl_opt</html>")
        solver = MagicMock()
        solver.render_page_sync.return_value = {
            "html": "<html><title>Just a moment...</title>cf_chl_opt</html>",
            "final_url": "https://cf-fail-once.example/item",
            "status": 403,
            "engine": "clearcote",
        }
        solver.solve_challenge_sync.return_value = {"success": False, "engine": "clearcote"}
        with patch("engine.route_http.urlopen", side_effect=err):
            res = orchestrate_explore("https://cf-fail-once.example/item", solver_daemon=solver, pass_check=True)
        self.assertTrue(res.get("gated"))
        self.assertTrue(res.get("verification_tried"), "explore_captcha must not re-run a second 35s solve")

    def test_hx_get_and_hx_post_links_are_extracted_and_followable(self) -> None:
        from engine.dom_cleaner import DomCleaner

        html = (
            "<html><body>"
            "<a class='download-btn' hx-get='/ckr1sd1wbuy0/download'>Download File 406.0MB</a>"
            "<button hx-post='/unlock/go'>Unlock</button>"
            "</body></html>"
        )
        c = DomCleaner(base_url="https://bzzhr.to/ckr1sd1wbuy0")
        c.feed(html)
        c.close()
        a_el = next(e for e in c.elements if e.tag == "a")
        b_el = next(e for e in c.elements if e.tag == "button")
        self.assertEqual(a_el.target_url, "https://bzzhr.to/ckr1sd1wbuy0/download")
        self.assertEqual(a_el.method, "GET")
        self.assertEqual(b_el.target_url, "https://bzzhr.to/unlock/go")
        self.assertEqual(b_el.method, "POST")

    def test_button_follower_detects_adblock_lock_in_title_and_language_neutral_collections(self) -> None:
        from engine.button_follower import _control_key, detect_disabled_blocker, detect_revealed_collection

        # anidl.org real shape: visible text is "Download", lock explanation is in title/aria_label.
        adblock_title = [
            {"visible": True, "disabled": True, "text": "Download", "title": "Disable your ad blocker to unlock downloads", "aria_label": "", "tag": "button", "href": ""},
        ]
        adblock_aria = [
            {"visible": True, "disabled": True, "text": "Download", "title": "", "aria_label": "Turn off your ad-blocker to download", "tag": "button", "href": ""},
        ]
        self.assertEqual(detect_disabled_blocker(adblock_title), "adblock_locked")
        self.assertEqual(detect_disabled_blocker(adblock_aria), "adblock_locked")
        self.assertIsNone(detect_disabled_blocker([{"visible": True, "disabled": True, "text": "Please wait 5s", "title": "", "aria_label": "", "tag": "button", "href": ""}]))

        before = [{"tag": "button", "text": "Download", "href": "", "visible": True, "disabled": False, "dom_region": "main"}]
        before_keys = {_control_key(c) for c in before}

        # English, German, Japanese numbered collections
        for labels in (
            [f"{i} Episode {i}: Title {i} 10 versions" for i in range(1, 9)],
            [f"Folge {i}" for i in range(1, 5)],
            [f"第{i}話" for i in range(1, 5)],
        ):
            after = before + [
                {"tag": "button", "text": lbl, "href": "", "visible": True, "disabled": False, "dom_region": "main"}
                for lbl in labels
            ]
            self.assertEqual(len(detect_revealed_collection(after, before_keys, key_fn=_control_key)), len(labels), labels)

        # Quality tier list
        qualities = before + [
            {"tag": "button", "text": q, "href": "", "visible": True, "disabled": False, "dom_region": "main"}
            for q in ("480p x264", "720p HEVC", "1080p HEVC", "2160p 4K")
        ]
        self.assertEqual(len(detect_revealed_collection(qualities, before_keys, key_fn=_control_key)), 4)

        # Mirror list
        mirrors = before + [
            {"tag": "a", "text": name, "href": f"https://{host}/f/1", "data_host": host, "classes": ["btn", "mirror"], "visible": True, "disabled": False, "dom_region": "main"}
            for name, host in (("Gofile", "gofile.io"), ("Pixeldrain", "pixeldrain.com"), ("BuzzHeavier", "bzzhr.to"))
        ]
        self.assertEqual(len(detect_revealed_collection(mirrors, before_keys, key_fn=_control_key)), 3)

        # Opposite: single next button and nav links must not trigger collection stop
        single = before + [{"tag": "button", "text": "Continue to Download", "href": "", "visible": True, "disabled": False, "dom_region": "main"}]
        self.assertEqual(detect_revealed_collection(single, before_keys, key_fn=_control_key), [])
        nav = before + [
            {"tag": "button", "text": f"Page {i}", "href": "", "visible": True, "disabled": False, "dom_region": "nav"}
            for i in range(1, 6)
        ]
        self.assertEqual(detect_revealed_collection(nav, before_keys, key_fn=_control_key), [])

    def test_is_incomplete_spa_shell_detects_truncated_json_and_unhydrated_body(self) -> None:
        from types import SimpleNamespace
        from engine.late_content import is_incomplete_spa_shell

        meta_only = [SimpleNamespace(element_classes=["structured-media"])]
        real_link = [SimpleNamespace(element_classes=[])]

        truncated_html = (
            '<html><head><script type="8b4609d0c3be79e2073b3972-module" src="/assets/app.js"></script></head>'
            '<body><script data-page="app" type="application/json">{"component":"games/show","isFeatured":fal</script></body></html>'
        )
        self.assertEqual(is_incomplete_spa_shell(truncated_html, meta_only), "truncated_json_script")
        self.assertEqual(is_incomplete_spa_shell(truncated_html, real_link), "")

        unhydrated_html = (
            '<html><head><script type="8b4609d0c3be79e2073b3972-module" src="/assets/app.js"></script></head>'
            '<body><div id="app"></div></body></html>'
        )
        self.assertEqual(is_incomplete_spa_shell(unhydrated_html, meta_only), "unhydrated_empty_body")
        self.assertEqual(is_incomplete_spa_shell(unhydrated_html, []), "unhydrated_empty_body")
        self.assertEqual(is_incomplete_spa_shell(unhydrated_html, real_link), "")

        plain_empty = "<html><body><p>Nothing here.</p></body></html>"
        self.assertEqual(is_incomplete_spa_shell(plain_empty, []), "")

    def test_wait_for_link_stability_waits_past_empty_shell_and_url_change(self) -> None:
        import asyncio
        from engine.late_content import wait_for_link_stability

        states = iter([
            {"ready": "complete", "url": "https://ex.test/game", "sig": "0:0:0", "emptyWithScripts": True},
            {"ready": "complete", "url": "https://ex.test/game", "sig": "0:0:0", "emptyWithScripts": True},
            {"ready": "complete", "url": "https://ex.test/game", "sig": "0:0:0", "emptyWithScripts": True},
            {"ready": "complete", "url": "https://ex.test/game", "sig": "3:1:5", "emptyWithScripts": False},
            {"ready": "complete", "url": "https://ex.test/game", "sig": "3:1:5", "emptyWithScripts": False},
            {"ready": "complete", "url": "https://ex.test/game", "sig": "3:1:5", "emptyWithScripts": False},
        ])
        calls = 0

        class _FakePage:
            async def evaluate(self, _script: str):
                nonlocal calls
                calls += 1
                return next(states, {"ready": "complete", "url": "https://ex.test/game", "sig": "3:1:5", "emptyWithScripts": False})

        asyncio.run(wait_for_link_stability(_FakePage(), max_wait=2.0, quiet_seconds=0.04, poll=0.02))
        self.assertGreaterEqual(calls, 6)

        url_change_states = iter([
            {"ready": "complete", "url": "https://ex.test/gate", "sig": "1:0:2", "emptyWithScripts": False},
            {"ready": "complete", "url": "https://ex.test/game", "sig": "1:0:2", "emptyWithScripts": False},
            {"ready": "complete", "url": "https://ex.test/game", "sig": "1:0:2", "emptyWithScripts": False},
            {"ready": "complete", "url": "https://ex.test/game", "sig": "1:0:2", "emptyWithScripts": False},
        ])
        url_calls = 0

        class _RedirectPage:
            async def evaluate(self, _script: str):
                nonlocal url_calls
                url_calls += 1
                return next(url_change_states, {"ready": "complete", "url": "https://ex.test/game", "sig": "1:0:2", "emptyWithScripts": False})

        asyncio.run(wait_for_link_stability(_RedirectPage(), max_wait=2.0, quiet_seconds=0.04, poll=0.02))
        self.assertGreaterEqual(url_calls, 4)

    def test_orchestrate_retries_incomplete_spa_shell_and_succeeds(self) -> None:
        from engine.explore_orchestrator import orchestrate_explore

        static_html = "<html><head><title>Making sure you're not a bot!</title></head><body>Checking browser</body></html>"
        truncated_html = (
            '<html><head><title>Game</title>'
            '<script type="8b4609d0c3be79e2073b3972-module" src="/assets/app.js"></script>'
            '<meta property="og:image" content="https://spa.example/cover.webp"></head>'
            '<body><script data-page="app" type="application/json">{"isFeatured":fal</script></body></html>'
        )
        hydrated_html = (
            '<html><head><title>Game</title></head><body>'
            '<h1>Game Download</h1>'
            '<a href="https://gofile.io/d/abc123">Download from Gofile</a>'
            '</body></html>'
        )
        render_calls: list[dict] = []

        class _FakeSolver:
            def render_page_sync(self, url: str, **kwargs):
                render_calls.append(dict(kwargs))
                if len(render_calls) == 1:
                    return {
                        "html": truncated_html,
                        "status": 200,
                        "headers": {},
                        "final_url": url,
                        "title": "Game",
                        "engine": "clearcote",
                        "cookies": {"anubis_auth": "ok"},
                        "user_agent": "UA",
                    }
                return {
                    "html": hydrated_html,
                    "status": 200,
                    "headers": {},
                    "final_url": url,
                    "title": "Game",
                    "engine": "clearcote",
                    "cookies": {"anubis_auth": "ok"},
                    "user_agent": "UA",
                }

        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(static_html)), \
             patch("engine.explore_orchestrator.detect_bot_protection", side_effect=lambda _s, _h, body, _c: ["pow_gate"] if "not a bot" in body else []):
            res = orchestrate_explore("https://spa.example/games/1", solver_daemon=_FakeSolver())

        self.assertEqual(len(render_calls), 2)
        self.assertGreaterEqual(render_calls[1].get("wait_seconds", 0), 2.5)
        self.assertEqual(render_calls[1].get("initial_cookies", {}).get("anubis_auth"), "ok")
        self.assertFalse(res["terminal"])
        self.assertTrue(any("gofile.io/d/abc123" in e["target_url"] for e in res["elements"]))

    def test_orchestrate_marks_persistent_incomplete_spa_shell_terminal(self) -> None:
        from engine.explore_orchestrator import orchestrate_explore
        from engine.host_capability import host_capability_cache

        host_capability_cache.invalidate("https://stubborn-spa.example/games/1")
        static_html = "<html><head><title>Making sure you're not a bot!</title></head><body>Checking browser</body></html>"
        truncated_html = (
            '<html><head><title>Game</title>'
            '<script type="8b4609d0c3be79e2073b3972-module" src="/assets/app.js"></script>'
            '<meta property="og:image" content="https://stubborn-spa.example/cover.webp"></head>'
            '<body><script data-page="app" type="application/json">{"isFeatured":fal</script></body></html>'
        )
        calls = 0

        class _StubbornSolver:
            def render_page_sync(self, url: str, **kwargs):
                nonlocal calls
                calls += 1
                return {
                    "html": truncated_html,
                    "status": 200,
                    "headers": {},
                    "final_url": url,
                    "title": "Game",
                    "engine": "clearcote",
                    "cookies": {"anubis_auth": "ok"},
                    "user_agent": "UA",
                }

        with patch("engine.explore_orchestrator.route_http.urlopen", return_value=_FakeHTTPResponse(static_html)), \
             patch("engine.explore_orchestrator.detect_bot_protection", side_effect=lambda _s, _h, body, _c: ["pow_gate"] if "not a bot" in body else []):
            res = orchestrate_explore("https://stubborn-spa.example/games/1", solver_daemon=_StubbornSolver())

        self.assertEqual(calls, 2)
        self.assertTrue(res["terminal"])
        self.assertEqual(res["outcome"], "no_assets")
        self.assertEqual(res["stage_errors"].get("clearcote_shell"), "truncated_json_script")
        self.assertIn("did not finish rendering", (res["terminal_reason"] or "").lower())
        self.assertIsNone(host_capability_cache.get("https://stubborn-spa.example/games/1"))

    def test_is_actionable_storage_url_filters_homepages_meta_routes_and_repo_pages(self) -> None:
        from engine.element_scorer import ElementScorer

        # Real downloadable targets remain actionable
        for url, host in (
            ("https://gofile.io/d/abc123", "gofile.io"),
            ("https://vikingfile.com/f/OkcWOA4iSI", "vikingfile.com"),
            ("https://mega.nz/#!abc!def", "mega.nz"),
            ("https://1fichier.com/?1kdsdsx31td1apyouhro", "1fichier.com"),
            ("https://github.com/org/app/releases/latest", "github.com"),
            ("https://github.com/org/app/releases/download/v1.0/app.zip", "github.com"),
            ("https://gitlab.com/org/app/-/archive/main/app.tar.gz", "gitlab.com"),
            ("https://dropbox.com/pricing/setup.zip", "dropbox.com"),
        ):
            self.assertTrue(ElementScorer.is_actionable_storage_url(url, host), f"expected True for {url}")

        # Homepages, marketing/account routes, Google Forms, and non-download forge pages are excluded
        for url, host in (
            ("https://vikingfile.com/", "vikingfile.com"),
            ("https://gofile.io", "gofile.io"),
            ("https://mega.nz/pricing", "mega.nz"),
            ("https://1fichier.com/login", "1fichier.com"),
            ("https://mediafire.com/terms", "mediafire.com"),
            ("https://github.com/sharpemu/sharpemu", "github.com"),
            ("https://github.com/org/app/issues/12", "github.com"),
            ("https://github.com/org/app/blob/main/README.md", "github.com"),
            ("https://gitlab.com/org/app", "gitlab.com"),
            ("https://codeberg.org/org/app", "codeberg.org"),
            ("https://docs.google.com/forms/d/e/123/viewform", "docs.google.com"),
        ):
            self.assertFalse(ElementScorer.is_actionable_storage_url(url, host), f"expected False for {url}")

    def test_extract_best_page_title_upgrades_bare_brand_spa_titles(self) -> None:
        from engine.live_dom_extractor import extract_best_page_title

        jsonld_html = (
            '<html><head><title>Axekin</title>'
            '<script type="application/ld+json">'
            '{"@context":"https://schema.org","@type":"VideoGame","name":"Cosmonious High"}'
            '</script></head><body></body></html>'
        )
        self.assertEqual(
            extract_best_page_title(jsonld_html, "https://www.axekin.com/games/PPSA09862", "Axekin"),
            "Cosmonious High",
        )
        # Informative titles are preserved untouched
        self.assertEqual(
            extract_best_page_title(jsonld_html, "https://www.axekin.com/games/PPSA09862", "Custom Game Title - Axekin"),
            "Custom Game Title - Axekin",
        )
        # Bare brand title on homepage is preserved (avoid overwriting with marketing slogan)
        og_home = '<html><head><meta property="og:title" content="Share freely and privately"></head><body><h1>Fast & Free</h1></body></html>'
        self.assertEqual(
            extract_best_page_title(og_home, "https://example.org/", "Example"),
            "Example",
        )
        # Falls back to og:title, then first informative <h1> when <title> is empty
        og_html = '<html><head><meta property="og:title" content="Super App v2.0"></head><body><h1>Home</h1></body></html>'
        self.assertEqual(
            extract_best_page_title(og_html, "https://example.org/app", ""),
            "Super App v2.0",
        )
        h1_html = '<html><body><h1>Home</h1><h1>Real Package Name</h1></body></html>'
        self.assertEqual(
            extract_best_page_title(h1_html, "https://example.org/pkg", ""),
            "Real Package Name",
        )


if __name__ == "__main__":
    unittest.main()

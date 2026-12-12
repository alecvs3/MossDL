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
                    expected_calls = 1 if outcome == "post" else 2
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


if __name__ == "__main__":
    unittest.main()

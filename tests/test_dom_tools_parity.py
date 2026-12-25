from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from engine.dom_cleaner import CleanedElement, DomCleaner, rust_dom_clean
from engine.element_scorer import ElementScorer, rust_dom_score
import engine.rust_orchestrator  # ensure real rust_session is bound before fallback tests patch it
from engine.telemetry import telemetry_bus


FIXTURE_RELEASE_PAGE = """
<!DOCTYPE html>
<html>
<head>
    <title>Cyber Archive Release v2.1</title>
    <link rel="icon" href="/assets/icon.png" />
    <style>.ad-banner { color: red; }</style>
    <script>var decoy = '<a href="https://evil.example/js">Decoy</a>';</script>
</head>
<body>
    <nav>
        <a href="https://portal.example/home">Home</a>
        <a href="https://portal.example/about">About</a>
    </nav>
    <div class="ad-banner">
        <a href="https://adsterra.com/click?id=1"><img alt="Fast Download AD" /></a>
    </div>
    <div style="position: fixed; width: 100vw; height: 100vh; z-index: 999999; opacity: 0;">
        <a href="https://monetag.com/pop">Overlay</a>
    </div>
    <main>
        <h2>Download Mirrors</h2>
        <div class="timer-box"><p>Your download link will be ready in 12 seconds</p></div>
        <a href="https://mega.nz/file/p1">Cyber_Archive.part1.rar</a>
        <a href="https://mega.nz/file/p2">Cyber_Archive.part2.rar</a>
        <a href="https://mediafire.com/file/xyz/Cyber_Archive_v2.1.iso">Direct Download (1.5 GB)</a>
        <a href="https://ouo.io/short123">Click here to download</a>
        <a href="https://x.com/intent/post?text=Cyber+Archive+download">Share on X</a>
        <form method="POST" action="/get-file" id="dl-form">
            <input type="hidden" name="csrf_token" value="tok_123" />
            <input type="hidden" name="file_id" value="42" />
            <button type="submit">Generate Download Link</button>
        </form>
        <button data-link-key="k1" data-post-id="900" data-shortcode-id="sc1">Mediafire</button>
    </main>
</body>
</html>
"""

SOURCE_URL = "https://portal.example/releases/cyber-archive"


def _live_dom_rpc_available() -> bool:
    """Return True only when transfer-core is built and wired for dom_clean/dom_score."""
    res = rust_dom_clean("<a href='https://example.com/a.zip'>a</a>", base_url="https://example.com")
    return res is not None


class TestDomToolsFallbackAndTelemetry(unittest.TestCase):
    def test_python_fallback_emits_structured_telemetry_when_core_unavailable(self) -> None:
        fake_sess = MagicMock()
        fake_sess.available.return_value = False

        events: list[dict] = []
        orig_record = telemetry_bus.record

        def capture(*args, **kwargs):
            events.append({"args": args, "kwargs": kwargs})
            return orig_record(*args, **kwargs)

        with patch("engine.rust_session.session", return_value=fake_sess), patch.object(
            telemetry_bus, "record", side_effect=capture
        ):
            cleaner = DomCleaner(base_url=SOURCE_URL)
            cleaner.feed(FIXTURE_RELEASE_PAGE)
            cleaner.close()

            scored = ElementScorer.score_all(
                cleaner.elements,
                source_url=SOURCE_URL,
                page_title=cleaner.page_title,
            )

        self.assertEqual(cleaner.page_title, "Cyber Archive Release v2.1")
        self.assertEqual(cleaner.favicon_url, "https://portal.example/assets/icon.png")
        self.assertTrue(cleaner.has_countdown_timer)
        self.assertEqual(cleaner.countdown_seconds, 12)
        self.assertGreaterEqual(len(cleaner.stripped_ads), 2)
        self.assertTrue(any(e.host == "mediafire.com" and e.category == "high_utility" for e in scored))
        self.assertTrue(any(e.host == "mega.nz" and e.is_multipart and e.multipart_total == 2 for e in scored))

        messages = [ev["kwargs"].get("message", "") for ev in events]
        self.assertTrue(
            any("[DOM_CLEAN_FALLBACK]" in m for m in messages),
            f"Expected [DOM_CLEAN_FALLBACK] telemetry, got {messages}",
        )
        self.assertTrue(
            any("[DOM_SCORE_FALLBACK]" in m for m in messages),
            f"Expected [DOM_SCORE_FALLBACK] telemetry, got {messages}",
        )

    def test_rpc_delegation_roundtrip_with_mock_session(self) -> None:
        fake_sess = MagicMock()
        fake_sess.available.return_value = True
        fake_sess.request.side_effect = [
            (
                {
                    "page_title": "Mocked Rust Title",
                    "favicon_url": "https://portal.example/fav.ico",
                    "elements": [
                        CleanedElement(
                            tag="a",
                            text="Download ISO (2.0 GB)",
                            target_url="https://mediafire.com/file/abc/os.iso",
                        ).to_dict()
                    ],
                    "stripped_ads": [],
                    "has_countdown_timer": False,
                    "countdown_seconds": None,
                    "countdown_source": "",
                    "countdown_parse_miss": False,
                },
                1,
            ),
            (
                {
                    "elements": [
                        {
                            "id": "deadbeef01234567",
                            "tag": "a",
                            "text": "Download ISO (2.0 GB)",
                            "target_url": "https://mediafire.com/file/abc/os.iso",
                            "host": "mediafire.com",
                            "score": 95,
                            "category": "high_utility",
                            "is_shortlink": False,
                            "method": "GET",
                            "form_data": None,
                            "filename_hint": "os.iso",
                            "size_hint": "2.0 GB",
                            "favicon": "",
                            "page_title": "",
                            "is_multipart": False,
                            "multipart_base": "",
                            "multipart_part": 0,
                            "multipart_total": 0,
                            "multipart_format": "",
                            "package_name": "",
                            "file_kind": "disk_images",
                            "followable": True,
                            "unfollowable_reason": None,
                            "format_id": None,
                            "media_extractor": None,
                            "payload_role": "core_payload",
                            "logical_group_id": "core_payload::os",
                            "mirror_host": "mediafire.com",
                            "is_best": True,
                            "dom_region": "main",
                            "is_chrome": False,
                            "element_id": "",
                            "element_classes": [],
                        }
                    ],
                    "star_dropped": False,
                    "star_dropped_context": None,
                },
                1,
            ),
        ]

        with patch("engine.rust_session.session", return_value=fake_sess):
            cleaner = DomCleaner(base_url=SOURCE_URL)
            cleaner.feed("<html></html>")
            cleaner.close()
            self.assertTrue(cleaner._used_rust)
            self.assertEqual(cleaner.page_title, "Mocked Rust Title")
            self.assertEqual(len(cleaner.elements), 1)

            scored = ElementScorer.score_all(
                cleaner.elements, source_url=SOURCE_URL, page_title=cleaner.page_title
            )
            self.assertEqual(len(scored), 1)
            self.assertEqual(scored[0].score, 95)
            self.assertEqual(scored[0].category, "high_utility")
            self.assertTrue(scored[0].is_best)

        self.assertEqual(fake_sess.request.call_args_list[0].args[0], "dom_clean")
        self.assertEqual(fake_sess.request.call_args_list[1].args[0], "dom_score")


class TestDomToolsLiveRpcParity(unittest.TestCase):
    def setUp(self) -> None:
        if not _live_dom_rpc_available():
            self.skipTest("transfer-core dom_clean/dom_score RPC not wired yet (awaiting Gate 1)")

    def test_clean_and_score_parity_python_vs_rust(self) -> None:
        py_cleaner = DomCleaner(base_url=SOURCE_URL, use_rust=False)
        py_cleaner.feed(FIXTURE_RELEASE_PAGE)
        py_cleaner.close()

        rs_cleaner = DomCleaner(base_url=SOURCE_URL, use_rust=True)
        rs_cleaner.feed(FIXTURE_RELEASE_PAGE)
        rs_cleaner.close()

        self.assertTrue(rs_cleaner._used_rust)
        self.assertEqual(rs_cleaner.page_title, py_cleaner.page_title)
        self.assertEqual(rs_cleaner.favicon_url, py_cleaner.favicon_url)
        self.assertEqual(rs_cleaner.has_countdown_timer, py_cleaner.has_countdown_timer)
        self.assertEqual(rs_cleaner.countdown_seconds, py_cleaner.countdown_seconds)

        py_urls = sorted(e.target_url for e in py_cleaner.elements)
        rs_urls = sorted(e.target_url for e in rs_cleaner.elements)
        self.assertEqual(rs_urls, py_urls)

        py_ads = sorted(e.target_url for e in py_cleaner.stripped_ads)
        rs_ads = sorted(e.target_url for e in rs_cleaner.stripped_ads)
        self.assertEqual(rs_ads, py_ads)

        py_scored = ElementScorer.score_all(
            py_cleaner.elements, source_url=SOURCE_URL, page_title=py_cleaner.page_title, use_rust=False
        )
        rs_scored = ElementScorer.score_all(
            py_cleaner.elements, source_url=SOURCE_URL, page_title=py_cleaner.page_title, use_rust=True
        )

        self.assertEqual(len(rs_scored), len(py_scored))
        py_by_url = {(e.tag, e.target_url, e.text): e for e in py_scored}
        rs_by_url = {(e.tag, e.target_url, e.text): e for e in rs_scored}
        self.assertEqual(set(rs_by_url.keys()), set(py_by_url.keys()))

        for key, py_item in py_by_url.items():
            rs_item = rs_by_url[key]
            self.assertEqual(rs_item.host, py_item.host, f"host mismatch for {key}")
            self.assertEqual(rs_item.score, py_item.score, f"score mismatch for {key}")
            self.assertEqual(rs_item.category, py_item.category, f"category mismatch for {key}")
            self.assertEqual(rs_item.is_shortlink, py_item.is_shortlink, f"shortlink mismatch for {key}")
            self.assertEqual(rs_item.is_multipart, py_item.is_multipart, f"multipart mismatch for {key}")
            self.assertEqual(rs_item.multipart_total, py_item.multipart_total, f"multipart_total mismatch for {key}")
            self.assertEqual(rs_item.file_kind, py_item.file_kind, f"file_kind mismatch for {key}")
            self.assertEqual(rs_item.is_chrome, py_item.is_chrome, f"is_chrome mismatch for {key}")
            self.assertEqual(rs_item.followable, py_item.followable, f"followable mismatch for {key}")

    def test_nitroflare_is_known_by_host_and_by_name(self) -> None:
        html = (
            '<main><h2>Mirrors</h2><a href="https://nitro.download/view/ABC123">Mirror one</a>'
            '<a href="https://nitroflare.com/view/ABC123">Mirror two</a>'
            '<button data-link-key="k1" data-post-id="9" data-shortcode-id="s1">Nitroflare</button></main>'
        )
        results = []
        for use_rust in (False, True):
            cleaner = DomCleaner(base_url=SOURCE_URL, use_rust=use_rust)
            cleaner.feed(html)
            cleaner.close()
            scored = ElementScorer.score_all(cleaner.elements, source_url=SOURCE_URL, page_title="", use_rust=use_rust)
            results.append(sorted((e.tag, e.text, e.host, e.mirror_host, e.score, e.category) for e in scored))
        self.assertEqual(len(results[0]), 3)
        self.assertIn("nitroflare.com", {row[3] for row in results[0] if row[0] == "button"})
        self.assertEqual(results[1], results[0])


if __name__ == "__main__":
    unittest.main()

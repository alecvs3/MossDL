"""Regression tests for generalized void/JS-driven anchor extraction and ranking."""

from __future__ import annotations

import os
import unittest

from engine.dom_cleaner import DomCleaner, is_interactive_void_anchor, is_void_href
from engine.element_scorer import ElementScorer
from engine.explore_orchestrator import rank_page_links


class TestVoidAnchorGeneralization(unittest.TestCase):
    def test_void_href_detection(self) -> None:
        for href in ("", "   ", "javascript:void(0)", "JavaScript:;", "#", "#top", "void(0)"):
            self.assertTrue(is_void_href(href), href)
        for href in ("https://example.com/file.zip", "/download/123", "https://host.co/abc#file.rar"):
            self.assertFalse(is_void_href(href), href)

    def test_interactive_void_anchor_predicate_excludes_nav_chrome(self) -> None:
        self.assertTrue(is_interactive_void_anchor(text="Download", attrs={"href": "javascript:void(0)"}, dom_region="main"))
        self.assertTrue(is_interactive_void_anchor(text="Download", attrs={"href": "javascript:void(0)"}, dom_region=""))
        self.assertTrue(is_interactive_void_anchor(text="Get File", attrs={"href": "#", "role": "button"}, dom_region="main"))
        self.assertFalse(is_interactive_void_anchor(text="Downloads", attrs={"href": "#"}, dom_region="nav", raw_href="#"))
        self.assertFalse(is_interactive_void_anchor(text="Download", attrs={"href": "javascript:void(0)"}, dom_region="nav", raw_href="javascript:void(0)"))
        self.assertFalse(is_interactive_void_anchor(text="Download", attrs={"href": "#downloads"}, dom_region="main", raw_href="#downloads"))
        self.assertFalse(is_interactive_void_anchor(text="Skip to downloads", attrs={"href": "#downloads"}, dom_region="main", raw_href="#downloads"))
        self.assertFalse(is_interactive_void_anchor(text="Read more", attrs={"href": "#"}, dom_region="main", raw_href="#"))

    def test_python_and_rust_preserve_and_rank_void_download_anchors(self) -> None:
        cases = [
            (
                "plain_js_void",
                '<nav><a href="/links/">Links</a><a href="#">Downloads</a></nav>'
                '<main><a href="javascript:void(0)">Download</a></main>',
                "Download",
            ),
            (
                "onclick_void_no_landmark",
                '<div><a href="/links/">Links</a></div>'
                '<div><a href="javascript:void(0)" onclick="go()">Download</a></div>',
                "Download",
            ),
            (
                "role_button_hash",
                '<main><a href="#" role="button">Download File</a><a href="/about">About</a></main>',
                "Download File",
            ),
            (
                "download_class_js_semicolon",
                '<main><a href="javascript:;" class="download-btn">Download Now</a><a href="/faq">FAQ</a></main>',
                "Download Now",
            ),
        ]
        for label, html, expected_top in cases:
            with self.subTest(case=label):
                cleaner = DomCleaner(base_url="https://example.test/item/1/")
                cleaner.feed(html)
                items, _ = rank_page_links(cleaner, html, "https://example.test/item/1/", contextual=True)
                self.assertTrue(items, f"{label}: no items returned")
                top = items[0]
                self.assertEqual(top.text, expected_top, f"{label}: top={top.text!r} score={top.score}")
                self.assertEqual(top.target_url, "", f"{label}: void href should clear target_url")
                self.assertTrue(top.followable, f"{label}: unfollowable_reason={top.unfollowable_reason}")
                self.assertEqual(top.category, "high_utility")
                self.assertGreaterEqual(top.score, 80)

    def test_python_fallback_clears_void_target_url_and_marks_followable(self) -> None:
        html = '<main><a href="javascript:void(0)">Download</a><a href="/links/">Links</a></main>'
        cleaner = DomCleaner(base_url="https://example.test/item/1/")
        # Exercise the pure-Python HTMLParser path directly.
        super(DomCleaner, cleaner).feed(html)
        dl = next((e for e in cleaner.elements if e.text == "Download"), None)
        self.assertIsNotNone(dl)
        assert dl is not None
        self.assertEqual(dl.target_url, "")
        scored = ElementScorer.score_element(dl, source_url="https://example.test/item/1/")
        self.assertTrue(scored.followable, scored.unfollowable_reason)
        self.assertGreaterEqual(scored.score, 50)


if __name__ == "__main__":
    unittest.main()

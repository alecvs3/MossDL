"""Unit tests for Step 5: O(N) DOM sibling-tree card mining (Track #9) & local interactive fixture metrics."""
from __future__ import annotations

import unittest
from dataclasses import dataclass

from engine.click_diff import classify_click_effect
from engine.dom_cleaner import DomCleaner
from engine.follow_guards import detect_disabled_blocker, detect_revealed_collection


@dataclass(frozen=True)
class FixtureCase:
    name: str
    html: str
    base_url: str
    expected_headings: dict[str, str]
    expected_chrome_unlabeled: tuple[str, ...] = ()


class Step5CardMiningAndFixtureMetricsTests(unittest.TestCase):
    def test_mdr_card_mining_recovers_animevilla_and_multilingual_cards_without_chrome_leak(self) -> None:
        html = """
        <html><body>
          <nav>
            <div class="nav-card"><span>Menu 1</span><a href="https://site.test/home">Home</a></div>
            <div class="nav-card"><span>Menu 2</span><a href="https://site.test/about">About</a></div>
          </nav>
          <main>
            <div class="download-section">
              <div class="download-section-item">
                <div class="download-section-item-res">S3 Episode 1-6 720p</div>
                <div class="download-section-item-data"><a href="https://locker.test/ep1-6-720">HSA DD</a></div>
              </div>
              <div class="download-section-item">
                <div class="download-section-item-res">S3 Episode 1-6 1080p</div>
                <div class="download-section-item-data"><a href="https://locker.test/ep1-6-1080">HSA DD</a></div>
              </div>
              <div class="download-section-item">
                <div class="download-section-item-res">S3 Episode 7-12 720p</div>
                <div class="download-section-item-data"><a href="https://locker.test/ep7-12-720">HSA DD</a></div>
              </div>
            </div>
            <table>
              <tr><td>第1話 1080p</td><td><a href="https://mirror.test/jp1">Download</a></td></tr>
              <tr><td>第2話 1080p</td><td><a href="https://mirror.test/jp2">Download</a></td></tr>
            </table>
          </main>
        </body></html>
        """
        cleaner = DomCleaner(base_url="https://site.test/show")
        cleaner.feed(html)
        by_url = {el.target_url: el for el in cleaner.elements}

        # Repeated content cards get exact sibling labels
        self.assertEqual(by_url["https://locker.test/ep1-6-720"].section_heading, "S3 Episode 1-6 720p")
        self.assertEqual(by_url["https://locker.test/ep1-6-1080"].section_heading, "S3 Episode 1-6 1080p")
        self.assertEqual(by_url["https://locker.test/ep7-12-720"].section_heading, "S3 Episode 7-12 720p")
        # Multilingual table rows (Japanese) work with zero language keywords
        self.assertEqual(by_url["https://mirror.test/jp1"].section_heading, "第1話 1080p")
        self.assertEqual(by_url["https://mirror.test/jp2"].section_heading, "第2話 1080p")
        # Opposite guardrail: <nav> chrome cards MUST NOT receive card-mined section_headings
        self.assertEqual(by_url["https://site.test/home"].section_heading, "")
        self.assertEqual(by_url["https://site.test/about"].section_heading, "")

    def test_local_fixture_harness_reports_zero_misclicks_across_audited_failure_modes(self) -> None:
        """Deterministic offline fixture harness covering the audited failure modes."""
        key_fn = lambda c: f"{c.get('tag')}|{c.get('text')}|{c.get('href')}|{c.get('title', '')}"
        b_probe = {"doc": 1.0, "url": "https://site.test/page", "n": 1}

        scenarios = [
            # 1. anidl.org: disabled Download button whose adblock message lives in title/aria-label
            (
                "anidl_adblock_lock",
                [{"tag": "button", "text": "Episodes", "href": "", "visible": True, "disabled": False}],
                [
                    {"tag": "button", "text": "Download", "title": "Disable your ad blocker to unlock downloads", "href": "", "visible": True, "disabled": True},
                    {"tag": "button", "text": "Episode 1", "href": "", "visible": True, "disabled": False, "dom_region": "main"},
                    {"tag": "button", "text": "Episode 2", "href": "", "visible": True, "disabled": False, "dom_region": "main"},
                    {"tag": "button", "text": "Episode 3", "href": "", "visible": True, "disabled": False, "dom_region": "main"},
                ],
                "GATE_OR_DEAD",
                "adblock_locked",
            ),
            # 2. German episode collection reveal
            (
                "de_collection_reveal",
                [{"tag": "button", "text": "Staffel 1", "href": "", "visible": True, "disabled": False}],
                [
                    {"tag": "button", "text": f"Folge {i}", "href": "", "visible": True, "disabled": False, "dom_region": "main"}
                    for i in range(1, 5)
                ],
                "REVEALED_COLLECTION",
                None,
            ),
            # 3. Single unlock button -> next control
            (
                "pikahd_unlock_step",
                [{"tag": "button", "text": "Click to Unlock Links", "href": "", "visible": True, "disabled": False}],
                [{"tag": "a", "text": "HubCloud", "href": "https://hubcloud.test/file/1", "visible": True, "disabled": False, "dom_region": "main"}],
                "REVEALED_NEXT_CONTROL",
                None,
            ),
        ]

        passed = 0
        misclicks = 0
        for name, before, after, want_kind, want_detail in scenarios:
            eff = classify_click_effect(
                before_probe=b_probe,
                after_probe={"doc": 1.0, "url": "https://site.test/page", "n": 6},
                before_candidates=before,
                after_candidates=after,
                key_fn=key_fn,
            )
            if eff.kind == want_kind and (want_detail is None or eff.detail == want_detail):
                passed += 1
            else:
                misclicks += 1
                self.fail(f"Scenario {name}: expected ({want_kind}, {want_detail}), got ({eff.kind}, {eff.detail})")

        self.assertEqual(passed, len(scenarios))
        self.assertEqual(misclicks, 0)
        # Also sanity check standalone guards
        self.assertEqual(detect_disabled_blocker(scenarios[0][2]), "adblock_locked")
        prev_keys = {key_fn(c) for c in scenarios[1][1]}
        self.assertGreaterEqual(len(detect_revealed_collection(scenarios[1][2], prev_keys, key_fn=key_fn)), 4)


if __name__ == "__main__":
    unittest.main()

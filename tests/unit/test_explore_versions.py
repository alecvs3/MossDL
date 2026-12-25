"""The current version of a file goes above older ones, and only where the names leave no doubt."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from engine import explore_versions as versions
from engine.element_scorer import MatrixElement
from engine.explore_orchestrator import _parse_html, rank_page_links

HOST = "https://tool.example/files/"


def item(name: str, score: int = 100, best: bool = False, text: str = "Download", **more) -> MatrixElement:
    return MatrixElement.from_dict({"id": name, "tag": "a", "text": text, "target_url": name if "://" in name else HOST + name, "score": score, "is_best": best,
                                    "category": "high_utility", **more})


class VersionTests(unittest.TestCase):
    def first(self, *names: str, title: str = "Tool downloads", page: str = "https://tool.example/download", **more) -> str:
        """The name of the only file left at the top, or "" when the order was left alone."""
        items = [item(name, best=index == 0) for index, name in enumerate(names)]
        changed = versions.prefer_current_version(items, more.get("headings", {}), title, page)
        best = [i for i in items if i.is_best]
        self.assertEqual(len(best), 1)
        self.assertTrue(all(i.score >= 70 for i in items), "every file stays listed")
        return best[0].id if changed else ""

    def test_versions_are_compared_as_numbers(self) -> None:
        for old, new in (("tool-1.2.9.zip", "tool-1.31.11.zip"), ("Tool_v1.2.rar", "Tool_v1.10.rar"), ("ac-11_40b.exe", "ac-11_51.exe"),
                         ("Tool-v2506-setup.exe", "Tool-v2606-setup.exe"), ("ToolWin64.2.2.exe", "ToolWin64.2.12.exe"),
                         ("Sky.Harbor.v1.2.rar", "Sky.Harbor.v1.10.rar"), ("v1.9/Setup.exe", "v1.10/Setup.exe")):
            with self.subTest(old=old, new=new):
                self.assertEqual(self.first(old, new), new)
                self.assertEqual(self.first(new, old), new)

    def test_a_beta_or_nightly_goes_below_the_finished_version(self) -> None:
        for beta, final in (("tool-3.0-beta2.exe", "tool-2.9.exe"), ("beta/tool.msi", "tool.release.msi"), ("testing/27.2/tool_27.2.msi", "stable/26.8/tool_26.8.msi"),
                            ("nightly/tool-setup.exe", "stable/tool-setup.exe"), ("releases/download/v0.4.0-dev.13/Setup.exe", "releases/latest/download/Setup.exe")):
            with self.subTest(beta=beta):
                self.assertEqual(self.first(beta, final), final)

    def test_latest_in_the_address_counts_as_current(self) -> None:
        self.assertEqual(self.first("tool-1.26.3.tar.gz", "tool-latest.tar.gz"), "tool-latest.tar.gz")

    def test_different_files_are_not_compared(self) -> None:
        for names in (("tool-1.2.exe", "helper-3.0.exe"), ("tool-1.2.exe", "tool-1.3.dmg"), ("tool-1.2-x64.exe", "tool-1.3-arm64.exe"),
                      ("tool-1.2-setup.exe", "tool-1.3-portable.exe"), ("tool-2.1-ubuntu-22.04.deb", "tool-2.1-ubuntu-24.04.deb"), ("tool-1.2-en.exe", "tool-1.3-de.exe"),
                      ("psp/v1.2/tool.7z", "wii/v1.3/tool.7z")):
            with self.subTest(names):
                self.assertEqual(self.first(*names), "")

    def test_an_unclear_version_is_left_alone(self) -> None:
        for names in (("mod-1.4-for-1.20.jar", "mod-1.3-for-1.21.jar"), ("tool-3.2.zip", "tool-2024.1.zip"), ("tool.zip", "tool-1.3.zip"), ("10.6.5.tar.gz", "10.7.0.tar.gz"),
                      ("tool-2019.zip", "tool-2020.zip"), ("get?v=1.2", "get?v=1.3")):
            with self.subTest(names):
                self.assertEqual(self.first(*names), "")

    def test_films_episodes_parts_and_updates_are_not_versions(self) -> None:
        for names in (("Sky.Harbor.2019.1080p.WEB-DL.mkv", "Sky.Harbor.2021.1080p.WEB-DL.mkv"), ("Sky.Harbor.S01E02.720p.zip", "Sky.Harbor.S01E03.720p.zip"),
                      ("Sky.Harbor.720p.x264.zip", "Sky.Harbor.2160p.x265.zip"), ("Sky.Harbor.part1.rar", "Sky.Harbor.part2.rar"), ("Sky.Harbor.Disc.1.1.iso", "Sky.Harbor.Disc.1.2.iso"),
                      ("Sky.Harbor.Update.v1.2.rar", "Sky.Harbor.Update.v1.3.rar"), ("Sky Harbor 01.zip", "Sky Harbor 02.zip")):
            with self.subTest(names):
                self.assertEqual(self.first(*names), "")

    def test_a_page_opened_for_an_older_version_is_left_alone(self) -> None:
        names = ("tool-1.2.9.zip", "tool-2.0.0.zip")
        self.assertEqual(self.first(*names, title="Tool 1.2.9 release"), "")
        self.assertEqual(self.first(*names, page="https://tool.example/releases/v1.2.9"), "")
        self.assertEqual(self.first(*names, title="Previous versions of Tool"), "")
        self.assertEqual(self.first(*names, title="Tool 2.0.0"), names[1])

    def test_the_pages_own_words_can_hold_it_back(self) -> None:
        names = ("tool-1.18.8.exe", "tool-1.19.31.exe")
        self.assertEqual(self.first(*names, headings={HOST + names[1]: "Development"}), "")
        items = [item(names[0], best=True, text="1.18.8 Current version"), item(names[1], text="1.19.31 Current version")]
        self.assertEqual(versions.prefer_current_version(items, {}, "Tool"), 0)

    def test_the_whole_ranking_stars_the_current_version(self) -> None:
        rows = "".join(f'<li><a href="{HOST}tool-{number}.zip">Download</a></li>' for number in ("1.2.9", "1.31.11", "1.4.0"))
        html = f"<html><head><title>Tool</title></head><body><main><h1>Tool</h1><ul>{rows}</ul></main></body></html>"
        with patch("engine.explore_orchestrator.star_likely", return_value=False):
            items = rank_page_links(_parse_html(html, HOST), html, "https://tool.example/download", contextual=True)[0]
        self.assertTrue(items[0].target_url.endswith("tool-1.31.11.zip"))


if __name__ == "__main__":
    unittest.main()

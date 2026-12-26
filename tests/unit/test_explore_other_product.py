"""Other programs linked from a program's page are not its downloads."""
from __future__ import annotations

import unittest
from unittest import mock

from engine import explore_orchestrator as explore
from engine import explore_systems

URL = "https://softsite.example/software/322-fancontrol.html"
OWN = '<a href="https://dl.softsite.example/f/FanControl.v290.rar">Download 14 MB</a>'
EDGE = ('On Windows 7 use Edge: <a href="https://dl.softsite.example/m/Microsoft.Edge.109.0.1518.140.x86.zip">32 bit</a>'
        ' - <a href="https://dl.softsite.example/m/Microsoft.Edge.109.0.1518.140.x64.zip">64 bit</a>')
RELATED = '<div><h3>Notes</h3><a href="https://softsite.example/881-picview.html">PicView 5.3.1 Win/Mac/Linux + Portable</a></div>'


def shown(title: str, article: str, after: str = "") -> set[str]:
    html = f"<html><head><title>{title}</title></head><body><article><h1>{title}</h1><p>{article}</p></article>{after}</body></html>"
    items, _ = explore.rank_page_links(explore._parse_html(html, URL), html, URL, contextual=True)
    return {item.target_url.rsplit("/", 1)[-1] for item in items if item.category == "high_utility" and not item.is_chrome}


class OtherProductTests(unittest.TestCase):
    def test_browser_offered_in_passing_is_not_a_found_download(self) -> None:
        self.assertEqual(shown("FanControl v290 + Portable", OWN + EDGE), {"FanControl.v290.rar"})

    def test_browser_page_keeps_its_files(self) -> None:
        self.assertEqual(len(shown("Microsoft Edge 109", EDGE)), 2)

    def test_helper_stays_when_nothing_else_carries_the_page_name(self) -> None:
        self.assertEqual(len(shown("FanControl v290", EDGE)), 2)

    def test_differently_named_files_of_the_maker_stay(self) -> None:
        other = '<a href="https://dl.softsite.example/b/BiduleInstaller.exe">Download</a>'
        self.assertIn("BiduleInstaller.exe", shown("FanControl v290", OWN + other))

    def test_version_ending_in_seven_is_not_seven_zip(self) -> None:
        other = '<a href="https://dl.softsite.example/b/Sensible-1.0.7.zip">Download</a>'
        self.assertIn("Sensible-1.0.7.zip", shown("FanControl v290", OWN + other))

    def test_related_article_is_not_an_installer(self) -> None:
        # The ranker favours links that name the reader's own system, so check each one on every machine.
        for system in ("windows", "macos", "linux"):
            with self.subTest(system=system), mock.patch.object(
                    explore_systems, "this_computer", return_value=(system, "x86_64")):
                self.assertNotIn("881-picview.html", shown("FanControl v290 + Portable", OWN, RELATED))


if __name__ == "__main__":
    unittest.main()

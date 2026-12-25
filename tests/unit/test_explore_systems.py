"""A page's download for this computer goes above the same page's downloads for other systems."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from engine import explore_systems as systems
from engine.explore_orchestrator import _parse_html, rank_page_links

URL = "https://tool.example/download"
MAC, DEB, EXE, ARM = (("Download", "https://tool.example/files/Tool-2.1.dmg"), ("Download", "https://tool.example/files/tool_2.1_amd64.deb"),
                      ("Download", "https://tool.example/files/Tool-2.1-x64-setup.exe"), ("Download", "https://tool.example/files/Tool-2.1-arm64-setup.exe"))


class SystemTests(unittest.TestCase):
    def ranked(self, *links: tuple[str, str], computer: tuple[str, str] = ("windows", "x86_64")):
        rows = "".join(f'<li><a href="{url}">{text}</a></li>' for text, url in links)
        html = f"<html><head><title>Tool</title></head><body><main><h1>Tool 2.1</h1><ul>{rows}</ul></main></body></html>"
        with patch.object(systems, "this_computer", return_value=computer), patch("engine.explore_orchestrator.star_likely", return_value=False):
            return rank_page_links(_parse_html(html, URL), html, URL, contextual=True)[0]

    def test_the_system_is_read_from_ending_then_name_folder_and_label(self) -> None:
        for url, text, system in (
            ("https://a.example/Tool.dmg", "Windows", "macos"), ("https://a.example/tool-win64.zip", "", "windows"),
            ("https://a.example/tool_linux_x64.tar.gz", "", "linux"), ("https://a.example/mac/tool.zip", "", "macos"),
            ("https://a.example/get?id=4", "Download for Windows", "windows"), ("https://a.example/tool-darwin.zip", "", "macos"),
            ("https://a.example/twin-winner.zip", "", ""), ("https://a.example/tool.zip", "Windows, Mac and Linux", ""),
        ):
            with self.subTest(url=url, text=text):
                self.assertEqual(systems.system_of(url, text), system)

    def test_this_computers_file_comes_first_whatever_the_order(self) -> None:
        for links in ((MAC, DEB, EXE), (EXE, DEB, MAC), (DEB, EXE, MAC)):
            with self.subTest(links):
                items = self.ranked(*links)
                self.assertEqual(items[0].target_url, EXE[1])
                self.assertFalse(any(item.is_best for item in items if item.target_url != EXE[1]))
        self.assertEqual(self.ranked(MAC, DEB, EXE, computer=("macos", "aarch64"))[0].target_url, MAC[1])
        self.assertEqual(self.ranked(MAC, DEB, EXE, computer=("linux", "x86_64"))[0].target_url, DEB[1])

    def test_the_other_files_stay_listed(self) -> None:
        items = self.ranked(MAC, DEB, EXE)
        self.assertTrue(all(item.score >= systems.SHOWN_SCORE for item in items if item.target_url in (MAC[1], DEB[1])))

    def test_the_chip_decides_between_two_files_for_this_system(self) -> None:
        self.assertEqual(self.ranked(MAC, ARM, EXE)[0].target_url, EXE[1])

    def test_a_page_without_a_file_for_this_computer_is_left_alone(self) -> None:
        with patch.object(systems, "this_computer", return_value=("windows", "x86_64")):
            items = self.ranked(MAC, DEB)
            before = [(item.target_url, item.score, item.is_best) for item in items]
            self.assertFalse(systems.prefer_this_system(items))
            self.assertEqual([(item.target_url, item.score, item.is_best) for item in items], before)


if __name__ == "__main__":
    unittest.main()

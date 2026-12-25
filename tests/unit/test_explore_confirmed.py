"""A file its host confirmed is as sure as can be, when it carries the page's name."""
from __future__ import annotations

import unittest

from engine.explore_confirmed import CONFIRMED_SCORE, confirmed_score

TITLE, URL = "Among Us VR Free Download (Build 14102022) – PlayHub", "https://playhub.net/among-us-vr-free-download/"


class ConfirmedScoreTests(unittest.TestCase):
    def test_a_file_named_after_the_page_is_lifted(self) -> None:
        for name, title, url in (
            ("Among Us VR - PlayHub.net.zip", TITLE, URL),
            ("Among-Us.rar", "Among Us Free Download (v2026.2.241.0 + Multiplayer) - GameVault", "https://gamevault.net/among-us-free-download/"),
            ("The.Wolf.Among.Us.Complete.First.Season.MULTi9-ElAmigos.part1.rar", "The.Wolf.Among.Us.Complete.First.Season.MULTi9-ElAmigos - Download", "https://release.test/en/9306"),
            ("Pyraxx_-_Through_Hell-(DWRF118)-WEB-FLAC-2026.rar", "Pyraxx - Through Hell [2026] FLAC", "https://music.test/download/1"),
        ):
            with self.subTest(name):
                self.assertEqual(confirmed_score(name, title, url), CONFIRMED_SCORE)

    def test_another_file_is_not(self) -> None:
        for name in ("OperaSetup.exe", "Setup.exe", "PlayHub Installer.exe", "PlayHub.net.url", "Black Myth Wukong.zip", "Among Trees.zip",
                     "a8f3c21b9d.zip", "Among Us VR", ""):
            with self.subTest(name):
                self.assertIsNone(confirmed_score(name, TITLE, URL))

    def test_a_page_without_a_title_confirms_nothing(self) -> None:
        self.assertIsNone(confirmed_score("Among Us VR.zip", "", URL))


if __name__ == "__main__":
    unittest.main()

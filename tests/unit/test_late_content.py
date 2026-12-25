"""Waiting for a download a page says is coming, and pressing the chosen button on a page a plugin knows."""
import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from engine import button_follower
from engine.late_content import wait_for_late_content
from tests.unit.test_explore_state_machine import _FakePage

START = "https://site.example/get"
BUTTON = {"index": 0, "tag": "button", "text": "Free Download", "href": "", "id": "real", "classes": [], "link_key": "",
          "disabled": False, "visible": True, "area": 4000.0}


class Looks:
    url = START

    def __init__(self, *states):
        self.states, self.looked = list(states), 0

    async def evaluate(self, _script):
        self.looked += 1
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        if isinstance(state, Exception):
            raise state
        return state


class LateContentTests(unittest.TestCase):
    def wait(self, page, **options):
        return asyncio.run(wait_for_late_content(page, poll=0.01, **options))

    def test_a_finished_page_is_not_held_up(self):
        for state in ({"waiting": False, "ready": False}, {"waiting": True, "ready": True}):
            page = Looks(state)
            self.assertEqual(self.wait(page), 0.0)
            self.assertEqual(page.looked, 1)

    def test_waits_until_the_download_appears(self):
        waiting = {"waiting": True, "ready": False}
        self.assertGreater(self.wait(Looks(waiting, waiting, {"waiting": True, "ready": True})), 0.0)

    def test_gives_up_and_survives_a_page_that_moves_on(self):
        waiting = {"waiting": True, "ready": False}
        self.assertAlmostEqual(self.wait(Looks(waiting), max_wait=0.05), 0.05, places=2)
        self.assertGreater(self.wait(Looks(waiting, RuntimeError("context destroyed"), {"waiting": False, "ready": False})), 0.0)


class ChosenButtonTests(unittest.TestCase):
    def follow(self, after: str, hint):
        plugins = MagicMock()
        plugins.provider_for.side_effect = lambda u: "siteplugin" if "site.example" in u else "gofile" if "gofile.io" in u else "generic"
        page = _FakePage(START, after_click_url=after, candidates=[dict(BUTTON)])
        with patch("engine.browser_solver.list_verdicts", return_value=AsyncMock(return_value=False)):
            return page, asyncio.run(button_follower.follow(page, START, plugins=plugins, button_hint=hint))

    def test_the_chosen_button_is_pressed_although_a_plugin_knows_the_page(self):
        page, result = self.follow("https://gofile.io/d/abc", {"text": "Free Download", "tag": "button", "element_id": "real"})
        self.assertEqual(page.clicked, 1)
        self.assertEqual((result.plugin_provider, result.final_url), ("gofile", "https://gofile.io/d/abc"))

    def test_the_plugin_gets_the_page_back_when_the_button_leads_nowhere(self):
        page, result = self.follow(START, {"text": "Free Download", "tag": "button", "element_id": "real"})
        self.assertGreaterEqual(page.clicked, 1)
        self.assertEqual((result.plugin_provider, result.final_url, result.error), ("siteplugin", START, None))

    def test_without_a_chosen_button_the_plugin_still_goes_first(self):
        page, result = self.follow("https://gofile.io/d/abc", None)
        self.assertEqual((page.clicked, result.plugin_provider), (0, "siteplugin"))


if __name__ == "__main__":
    unittest.main()

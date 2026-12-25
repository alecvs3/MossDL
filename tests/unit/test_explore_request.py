"""A described file goes through the search only when the setting is on, and sign-ins stay on their own site."""
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

from engine import explore_request
from engine.explore_auth import ExploreAuth
from engine.explore_search import PickUnavailable


def service(on: bool = True):
    return SimpleNamespace(
        _ui_settings=lambda: {"general": {"exploreRequest": on}},
        _loop=SimpleNamespace(call_soon_threadsafe=lambda fn, *a: fn(*a)), events=SimpleNamespace(emit=MagicMock()))


class RequestTextTests(unittest.TestCase):
    def test_off_by_default_and_blank_means_no_search(self) -> None:
        self.assertEqual(explore_request.request_text(service(False), {"request": "tool"}), "")
        self.assertEqual(explore_request.request_text(service(), {"request": "   "}), "")
        self.assertEqual(explore_request.request_text(service(), {}), "")

    def test_spaces_are_tidied_and_length_is_limited(self) -> None:
        self.assertEqual(explore_request.request_text(service(), {"request": "  tool \n for  mac "}), "tool for mac")
        self.assertEqual(len(explore_request.request_text(service(), {"request": "x" * 999})), explore_request.MAX_REQUEST)


class PageAuthTests(unittest.TestCase):
    def setUp(self) -> None:
        self.typed = ExploreAuth(username="me", password="secret")
        self.secrets = MagicMock()
        self.secrets.get_provider_secrets.return_value = {"cookies": "a=b"}

    def auth(self, page: str, raw=None) -> ExploreAuth:
        return explore_request.page_auth("https://one.example.org/x", page, raw, self.typed, self.secrets)

    def test_typed_sign_in_stays_on_its_own_origin(self) -> None:
        self.assertIs(self.auth("https://one.example.org/y"), self.typed)
        for other in ("https://two.example.org/y", "http://one.example.org/y", "https://one.example.org:8443/y", "https://example.net/"):
            self.assertEqual(self.auth(other).password, "", other)

    def test_saved_sign_ins_can_be_refused(self) -> None:
        self.assertEqual(self.auth("https://example.net/").cookies, "a=b")
        self.assertEqual(self.auth("https://example.net/", {"use_saved": False}).cookies, "")


class SearchPageTests(unittest.TestCase):
    def test_picker_failure_returns_the_ordinary_page(self) -> None:
        page = {"url": "https://e.org/", "elements": [{"id": "1", "target_url": "https://e.org/a.zip", "text": "A"}]}
        with unittest.mock.patch.object(explore_request, "find_file", side_effect=lambda g, u, crawl, **k: (crawl(u, True), (_ for _ in ()).throw(PickUnavailable("gone")))):
            out = explore_request.search_page(service(), "tool", "https://e.org/", lambda: page, MagicMock())
        self.assertEqual(out["elements"], page["elements"])
        self.assertTrue(out["pick_unavailable"])

    def test_cancel_reaches_a_running_search_and_cleans_up(self) -> None:
        opened, release = threading.Event(), threading.Event()

        def start() -> dict:
            opened.set()
            release.wait(5)
            return {"url": "https://e.org/", "elements": []}
        done: list[dict] = []
        worker = threading.Thread(target=lambda: done.append(
            explore_request.search_page(service(), "tool", "https://e.org/", start, MagicMock(), "ui-1")))
        worker.start()
        self.assertTrue(opened.wait(5))
        self.assertEqual(explore_request.cancel_search("ui-1"), {"cancelled": True})
        release.set()
        worker.join(5)
        self.assertEqual(done[0]["pick"]["stopped"], "cancelled")
        self.assertEqual(explore_request.cancel_search("ui-1"), {"cancelled": False})


if __name__ == "__main__":
    unittest.main()

"""When Explore listens to the no-description model, and when it leaves the ordinary ranking alone."""
import unittest

from engine.element_scorer import MatrixElement
from engine.explore_likely import star_likely

PAGE = "https://tool.example/"


def link(name, score=30, **extra):
    base = dict(id=name, tag="a", text=name, target_url=f"https://tool.example/{name}", method="GET",
                host="tool.example", score=score, category="candidate", rationale="")
    item = MatrixElement.from_dict({**base, **extra})
    item.group_path = extra.get("group_path", [])
    return item


def says(first, **extra):
    return lambda _params: {"first": first, "lead": 2.0, "clear": True, "is_file": True, "download_word": True, **extra}


class StarLikelyTests(unittest.TestCase):
    def test_moves_the_star_and_lifts_a_link_the_page_would_hide(self):
        items = [link("tool-linux.AppImage", 90, is_best=True), link("tool-setup.exe", 15, is_chrome=True)]
        self.assertTrue(star_likely(items, PAGE, says(1)))
        self.assertEqual([i.is_best for i in items], [False, True])
        self.assertEqual((items[1].score, items[1].category, items[1].is_chrome), (90, "high_utility", False))

    def test_several_github_builds_are_not_mirrors(self):
        at = lambda name: dict(host="github.com", target_url=f"https://github.com/o/r/releases/download/v1/{name}")
        self.assertTrue(star_likely([link("a.zip", 80, **at("a.zip")), link("b.exe", 40, **at("b.exe"))], PAGE, says(1)))

    def test_stars_the_better_label_of_one_address(self):
        same = dict(target_url="https://tool.example/get")
        items = [link("home", 5), link("Get", 60, **same), link("1,204 people commented", 0, **same)]
        self.assertTrue(star_likely(items, PAGE, says(1, is_file=False)))
        self.assertEqual([i.is_best for i in items], [False, True, False])

    def test_a_settled_listing_is_left_alone(self):
        items = [link("a.zip", 80, is_best=True), link("b.zip", 40)]
        self.assertFalse(star_likely(items, PAGE, lambda _p: self.fail("the model should not be asked"), listing=True))

    def test_paid_plans_are_never_offered_to_the_model(self):
        for text in ("AdAll hosters. One price.Get Premium", "Get Pro", "Upgrade to Plus", "Go Premium now"):
            with self.subTest(text):
                asked = []
                items = [link("about", 40), link("advert", 0, text=text), link("Get MyApp", 40)]
                self.assertTrue(star_likely(items, PAGE, lambda p: asked.extend(p["links"]) or says(1, is_file=False)(p)))
                self.assertEqual([i["text"] for i in asked], ["about", "Get MyApp"])
                self.assertEqual((items[1].score, items[1].is_best, items[2].is_best), (0, False, True))

    def test_product_names_that_start_like_a_plan_stay(self):
        for text in ("Get Pro Tools", "Get Plus Player"):
            with self.subTest(text):
                self.assertTrue(star_likely([link("about", 40), link("app", 40, text=text)], PAGE, says(1, is_file=False)))

    def test_files_only_ignores_page_links_but_not_files(self):
        pair = lambda: [link("a", 40), link("b", 40)]
        self.assertFalse(star_likely(pair(), PAGE, says(1, is_file=False), files_only=True))
        self.assertTrue(star_likely(pair(), PAGE, says(1), files_only=True))

    def test_leaves_the_page_alone(self):
        pair = lambda **extra: [link("a.zip", 80, is_best=True), link("b.zip", 40, **extra)]
        never = lambda _params: self.fail("the model should not be asked")
        cases = {
            "parts": (pair(is_multipart=True), never),
            "listing": (pair(group_path=["2026"]), never),
            "magnet": (pair(target_url="magnet:?xt=urn:btih:0"), never),
            "mirrors": ([link("a", 80, is_best=True, host="mediafire.com", target_url="https://mediafire.com/file/a"),
                         link("b", 40, host="gofile.io", target_url="https://gofile.io/d/b")], never),
            "mirror on an unknown host": ([link("a", 80, is_best=True, host="send.now", target_url="https://send.now/a"),
                                           link("b.zip", 40, host="newlocker.example", target_url="https://newlocker.example/b.zip")], never),
            "button": ([link("get", 90, is_best=True, tag="button", method="POST"), link("a.zip"), link("b.zip")], never),
            "no clear lead": (pair(), says(1, clear=False)),
            "not a download": (pair(), says(1, is_file=False, download_word=False)),
            "about a release": ([link("a.zip", 60, is_best=True), link("Release notes", 40)], says(1, is_file=False)),
            "app already sure": ([link("a.zip", 92, is_best=True), link("downloads", 20)], says(1, is_file=False)),
            "another site's page, ruled out": ([link("a.zip", 80, is_best=True), link("shop", 15, host="shop.example", target_url="https://shop.example/me")],
                                               says(1, is_file=False)),
            "same-site low-score login page": ([link("HSA DD", 27, is_best=True), link("Log Me In", 5, target_url="https://tool.example/login")],
                                               says(1, is_file=False)),
            "same-site low-score page": ([link("HSA DD", 27, is_best=True), link("Downloads", 12, target_url="https://tool.example/dl")],
                                         says(1, is_file=False)),
            "auth link with high score": ([link("HSA DD", 27, is_best=True), link("Log Me In", 40, target_url="https://tool.example/signin")],
                                          says(1, is_file=False)),
            "help page on low-confidence page": ([link("HSA DD", 27, is_best=True), link("How To Download Anime", 40, target_url="https://tool.example/tutorial/")],
                                                 says(1, is_file=False)),
            "checksum": (pair(file_kind="checksums"), says(1)),
            "no links": (pair(), says(None)),
            "older helper": (pair(), lambda _params: None),
        }
        for name, (items, ask) in cases.items():
            with self.subTest(name):
                self.assertFalse(star_likely(items, PAGE, ask))
                self.assertEqual([i.is_best for i in items][:2], [True, False])


if __name__ == "__main__":
    unittest.main()

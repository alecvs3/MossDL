"""Download choices with their links in a panel elsewhere on the page are listed with the way to them."""
import unittest

from engine.background_media import hold_back_background_video
from engine.choice_panels import find_choices
from engine.choice_presses import needs_presses, pressed_choices
from engine.explore_orchestrator import _parse_html, rank_page_links

URL = "https://games.example.test/some-game"


def read(body, title="Some Game", url=URL):
    html = f"<html><head><title>{title}</title></head><body>{body}</body></html>"
    cleaner = _parse_html(html, url)
    return html, cleaner, rank_page_links(cleaner, html, url, contextual=True)[0]


def shown(items):
    return {item.target_url: item for item in items if item.target_url and not item.is_chrome and item.score >= 50}


MIRRORS = """<button @click="pick('gofile')"><img alt="gofile">gofile</button><button @click="pick('datanodes')">datanodes</button>
<div x-show="picked === 'gofile'"><a href="https://gofile.io/d/AbC123">Some.Game.zip</a></div>
<div x-show="picked === 'datanodes'"><a href="https://datanodes.to/abc123def456/Some.Game.zip">Some.Game.zip</a></div>"""


def version(n, name, extra=""):
    return f"""<button aria-controls="v-{n}">{name} <span>1.{n} GB</span></button><div id="v-{n}" style="display:none">
      <p>Enlaces directos</p><ul><li><a href="https://gofile.io/d/direct{n}">Gofile</a></li>{extra}</ul></div>"""


SIDEBAR = '<div id="game-sidebar">' + version(2, "v2.1") + version(1, "v2.0") + '<a href="/other-game">Otro juego</a></div>'
VIDEO = '<video autoplay loop muted playsinline><source src="https://files.catbox.moe/qwerty.mp4" type="video/mp4"></video>'


class Panels(unittest.TestCase):
    def test_one_file_on_several_hosts_is_one_group(self):
        items = shown(read(MIRRORS)[2])
        self.assertEqual({"https://gofile.io/d/AbC123", "https://datanodes.to/abc123def456/Some.Game.zip"}, set(items))
        self.assertTrue(all(item.mirrors for item in items.values()))
        self.assertEqual(1, sum(item.is_best for item in items.values()))

    def test_versions_in_a_sidebar_name_the_way_to_each_link(self):
        items = shown(read(SIDEBAR)[2])
        self.assertEqual("Gofile - v2.1 / Enlaces directos", items["https://gofile.io/d/direct2"].text)
        self.assertEqual("1.2 GB", items["https://gofile.io/d/direct2"].size_hint)
        self.assertTrue(items["https://gofile.io/d/direct2"].is_best)
        self.assertNotIn("https://games.example.test/other-game", items)

    def test_switched_off_and_paid_choices_are_left_out(self):
        extra = '<li><a href="https://mega.nz/file/x1#y">Premium</a></li>'
        off = version(3, "v3.0").replace("<button", "<button disabled")
        html, cleaner, _ = read(SIDEBAR + version(4, "Donadores") + off + version(5, "v1.9", extra))
        found = {choice.url for choice in find_choices(html, URL, cleaner.elements)}
        self.assertEqual({f"https://gofile.io/d/direct{n}" for n in (1, 2, 5)}, found)

    def test_a_menu_inside_a_menu(self):
        inner = '<details><summary>ミラー</summary><a href="https://gofile.io/d/inner1">Gofile</a><a href="https://mega.nz/file/a1#k">Mega</a></details>'
        items = shown(read(f"<details><summary>バージョン 2.1</summary>{inner}</details>")[2])
        self.assertEqual("Mega - バージョン 2.1 / ミラー", items["https://mega.nz/file/a1#k"].text)

    def test_social_links_in_tabs_are_no_choices(self):
        html, cleaner, _ = read(version(1, "Follow us").replace("gofile.io/d/direct1", "twitter.com/someone/status/1")
                                + version(2, "More").replace("gofile.io/d/direct2", "github.com/some/project"))
        self.assertEqual([], find_choices(html, URL, cleaner.elements))


class BackgroundVideo(unittest.TestCase):
    def test_it_gives_way_to_the_download(self):
        items = read(VIDEO + SIDEBAR)[2]
        video = next(item for item in items if item.target_url.endswith(".mp4"))
        self.assertEqual(("page_media", False), (video.payload_role, video.is_best))
        self.assertTrue(items[0].target_url.startswith("https://gofile.io/"))

    def test_a_clips_own_page_keeps_its_clip(self):
        for title, body in (("Some clip", VIDEO), ("qwerty", VIDEO + SIDEBAR), ("Some Game", VIDEO.replace("<video", "<video controls") + SIDEBAR)):
            html, _, items = read(body, title)
            video = next((item for item in items if item.target_url.endswith(".mp4")), None)
            self.assertIsNotNone(video, title)
            self.assertNotEqual("page_media", video.payload_role, title)
            self.assertEqual(0, hold_back_background_video(html, URL, title, items), title)


class Presses(unittest.TestCase):
    def needed(self, body, title="Some Game"):
        html, _, items = read(body, title)
        return needs_presses(html, title, items)

    def test_only_a_choice_without_links_needs_pressing(self):
        self.assertFalse(self.needed("<button>Gofile</button><button>Mega</button>"), "rows of their own, which Follow presses")
        self.assertTrue(self.needed('<button aria-expanded="false">Версия 2.1</button>'))
        self.assertTrue(self.needed('<button aria-expanded="false">Espejos</button>', "Descargar Some Game"))
        self.assertFalse(self.needed(SIDEBAR + "<button>Mega</button>"), "good links are there")
        self.assertFalse(self.needed('<button aria-expanded="false">What is this for?</button>', "Download Some Game"))
        self.assertFalse(self.needed("<button disabled>Gofile</button><button aria-expanded='false'>Premium 2.1</button>"))

    def test_what_a_press_brought_is_checked(self):
        def link(url, text="", *path, left=False):
            return {"url": url, "text": text, "path": list(path), "left": left}
        got = pressed_choices({"links": [
            link("https://gofile.io/d/AbC123", "", "v2.1", "Gofile", left=True),
            link("https://games.example.test/go/7", "", "v2.1", "Mega", left=True),
            link("https://offers.example.net/win", "", "v2.1", "MediaFire", left=True),
            link("https://gofile.io/", "Gofile", "v2.1"),
            link("https://mega.nz/file/a1#k", "Premium", "v2.1"),
        ]}, URL)
        self.assertEqual([("https://gofile.io/d/AbC123", ("v2.1",), "Gofile"), ("https://games.example.test/go/7", ("v2.1",), "Mega")],
                         [(c.url, c.path, c.text) for c in got])


if __name__ == "__main__":
    unittest.main()

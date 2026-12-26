"""Mirror buttons say which host they use; help pages never beat a download. Cut down from a game site, 2026-12-24."""
from __future__ import annotations

import base64
import unittest
from unittest.mock import patch

from engine.concurrency_auditor import CooldownStatus
from engine.explore_likely import star_likely
from engine.element_scorer import MatrixElement
from engine.explore_mirror_choice import host_terms
from engine.explore_mirror_links import carried_host
from engine.explore_other_product import is_help_page
from engine.outgoing_links import _read
from tests.unit.test_explore_likely import link, says
from tests.unit.test_explore_release_pages import page, ranked, shown

URL = "https://games.example/among-us-free-pc-download"


def carry(address: str) -> str:
    return "/api/dl/among-us/" + base64.urlsafe_b64encode(address.encode()).decode().rstrip("=")


def button(href: str, label: str = "Download (1.4GB)", said: str = "") -> str:
    aria = f' aria-label="{said}"' if said else ""
    return f'<div><div><p>{said.rpartition(" ")[2]}</p><p>The whole game in one file</p></div><a href="{href}"{aria}>{label}</a></div>'


YARD, DRIVE = carry("https://filesyard.com/f/ABCdef8gHi"), carry("https://dropdrive.rip/d/3abCDeFG")
HELP = "<h3>How to install Among Us</h3><p>Still stuck? <a href='/help/install-on-windows'>Read the install help</a></p>"


def game(buttons: str, heading: str = "Any of these 2 mirrors works") -> str:
    return page("Among Us Free Download (Build 26576233)", f"<main><h1>Among Us</h1><h3>{heading}</h3>{buttons}{HELP}</main>")


class MirrorLinkTests(unittest.TestCase):
    def test_mirrors_are_named_grouped_and_open_the_sites_own_address(self) -> None:
        items = ranked(game(button(YARD, said="Download from FilesYard") + button(DRIVE, said="Download from DropDrive")), URL)
        first, second = items[:2]
        self.assertEqual([first.text, second.text], ["Download (1.4GB) - FilesYard", "Download (1.4GB) - DropDrive"])
        self.assertEqual([first.mirror_host, second.mirror_host], ["filesyard.com", "dropdrive.rip"])
        self.assertEqual([first.target_url, second.target_url], ["https://games.example" + YARD, "https://games.example" + DRIVE])
        self.assertEqual(first.mirrors, [{"host": "dropdrive.rip", "url": second.target_url, "terms": None}])
        self.assertTrue(first.logical_group_id and first.logical_group_id == second.logical_group_id)
        self.assertEqual([item.text for item in items if item.is_best], [first.text])
        self.assertEqual(len(shown(items)), 2)

    def test_the_host_comes_from_the_label_or_the_address_alone(self) -> None:
        said = ranked(game(button("/api/dl/1", said="Download from FilesYard") + button("/api/dl/2", said="Download from DropDrive")), URL)
        self.assertEqual({item.mirror_host for item in said[:2]}, {"filesyard", "dropdrive"})
        carried = ranked(game(button(YARD) + button(DRIVE)), URL)
        self.assertEqual({item.text for item in carried[:2]}, {"Download (1.4GB) - filesyard.com", "Download (1.4GB) - dropdrive.rip"})

    def test_links_that_may_be_different_files_are_not_grouped(self) -> None:
        for name, html in (
            ("no mention of mirrors", game(button(YARD, "Download") + button(DRIVE, "Download"), "Downloads")),
            ("one host twice", game(button(YARD) + button(carry("https://filesyard.com/f/other")) + button(DRIVE))),
            ("different sizes", game(button(YARD, "Download (1.4GB)") + button(DRIVE, "Download (900MB)"))),
        ):
            with self.subTest(name):
                self.assertFalse([item for item in ranked(html, URL) if item.mirrors])

    def test_carried_addresses(self) -> None:
        self.assertEqual(carried_host("https://games.example" + YARD), "filesyard.com")
        self.assertEqual(carried_host("https://games.example/go?to=https%3A%2F%2Fdropdrive.rip%2Fd%2F1"), "dropdrive.rip")
        for url in (URL, "https://games.example/file/0123456789abcdef0123456789abcdef", "https://games.example/загрузить-игру-бесплатно"):
            self.assertEqual(carried_host(url), "", url)
        self.assertIsNone(_read("загрузить-игру"))


def row(*links: tuple[str, str], css: str = "enjoy-css") -> str:
    """The download block of gamevault.net."""
    anchors = "".join(f'<a href="{url}" class="{css}" target="_blank" rel="nofollow noopener">{label}</a>' for label, url in links)
    return page("Among Us Free Download (v2026.2.241.0)", f"<h1>Among Us Free Download</h1><h3>Game Info</h3><div><div>{anchors}</div></div>")


NODES, AKIRA, VIKING = (("DataNodes", "https://filekeeper.net/abc123def456/Among-Us.rar"), ("AkiraBox", "https://akirabox.example/ABCDEFg6Hi1j/file"),
                        ("ViKinG", "https://vikingfile.com/f/AbcDEfgh7i"))


KNOWN = f"{VIKING[1]}#Among-Us.rar"


def parted(urls: tuple[str, ...], control: str, before_last: str = "") -> dict[str, int]:
    """Scores of links all labelled "Download", each in a block of its own followed by the control."""
    blocks = [f'<div><span>Server</span><a href="{url}" class="mirror">Download \u2197</a>{control.replace("{n}", str(n))}</div>' for n, url in enumerate(urls)]
    blocks.insert(-1, before_last)
    return {item.target_url: item.score for item in ranked(page("Among Us", f"<main><h1>Among Us</h1>{''.join(blocks)}</main>"), URL)}


class HostRowTests(unittest.TestCase):
    def mirrors(self, html: str) -> dict[str, str]:
        return {item.host: item.text for item in ranked(html, URL) if item.category == "high_utility" and item.mirrors}

    def test_an_unknown_host_beside_known_ones_is_a_mirror(self) -> None:
        self.assertEqual(self.mirrors(row(NODES, AKIRA, VIKING)),
                         {"filekeeper.net": "DataNodes - filekeeper.net", "akirabox.example": "AkiraBox", "vikingfile.com": "ViKinG"})

    def test_one_known_host_vouches_only_for_a_link_named_after_its_host(self) -> None:
        self.assertIn("akirabox.example", self.mirrors(row(AKIRA, VIKING)))
        self.assertEqual(self.mirrors(row(("Fast server", AKIRA[1]), VIKING)), {})

    def test_adverts_offers_and_social_links_stay_out(self) -> None:
        for link in (("NordVPN", "https://nordvpn.example/aB3dEf9hJk"), ("Get Premium", "https://akirabox.example/aB3dEf9hJk"), ("Discord", "https://discord.gg/aB3dEf9hJk"),
                     ("Telegram", "https://t.me/aB3dEf9hJk"), ("Turbo", "https://turbo.example/"), ("Turbo", "https://turbo.example/best-download-manager"), ("Turbo", "https://turbo.example/best-deal-2026"),
                     ("Turbo", "https://turbo.example/aB3dEf9hJk?aff=12"), ("Steam", "https://store.steampowered.com/app/945360aB")):
            with self.subTest(link):
                self.assertEqual(set(self.mirrors(row(NODES, link, VIKING))), {"filekeeper.net", "vikingfile.com"})

    def test_front_pages_and_project_pages_vouch_for_nothing(self) -> None:
        for links in ((("Dropbox", "http://www.dropbox.com/"), ("OneDrive", "https://onedrive.live.com/")),
                      (("CurseForge", "https://www.curseforge.com/minecraft/shaders/voyager-shader-2-0"), ("Modrinth", "https://modrinth.com/shader/voyager-shader-2.0"))):
            with self.subTest(links):
                self.assertEqual(self.mirrors(row(*links)), {})

    def test_a_link_of_another_shape_is_not_part_of_the_row(self) -> None:
        html = row(NODES, VIKING).replace("</div></div>", f'<a href="{AKIRA[1]}" class="banner">AkiraBox</a></div></div>')
        self.assertNotIn("akirabox.example", self.mirrors(html))

    def test_a_control_repeated_in_every_row_does_not_part_the_mirrors(self) -> None:
        """Each mirror has the same label, and the site's own "Request Update" or a copy button stands between them."""
        new = "https://newhost.example.test/d/zOd0bVkuc"
        for control in ('<a href="/report" class="mirror broken">Request Update</a>', '<a href="/report?id={n}" class="mirror broken">Request Update</a>',
                        '<button class="copy">Copy link</button>'):
            with self.subTest(control):
                scores = parted((KNOWN, new, NODES[1]), control)
                known = min(scores[KNOWN], scores[NODES[1]])
                self.assertGreaterEqual(known, 75)
                self.assertEqual(scores[new], known - 5, scores)

    def test_other_links_between_or_beside_mirrors_are_not_lifted(self) -> None:
        control = '<a href="/report" class="mirror broken">Request Update</a>'
        for url in ("https://fastvpn.example.test/aB3dEf9hJk", "https://deals.example.test/aB3dEf9hJk?aff=12", "https://tool.example.test/",
                    "https://tool.example.test/how-to-download", "https://discord.gg/aB3dEf9hJk", "https://ko-fi.com/aB3dEf9hJk"):
            with self.subTest(url):
                self.assertLess(parted((KNOWN, url, NODES[1]), control)[url], 70)
        new = "https://newhost.example.test/d/zOd0bVkuc"
        with self.subTest("one known host is not enough for a link that does not name its own"):
            self.assertLess(parted((KNOWN, new), control)[new], 70)
        with self.subTest("the same label under another heading"):
            html = page("Among Us", f"<main><h1>Among Us</h1><div><span>Server</span><a href='{KNOWN}' class='mirror'>Download \u2197</a>{control}</div><div><span>Server</span><a href='{NODES[1]}' class='mirror'>Download \u2197</a>{control}</div><h3>Tools we like</h3><div><span>Server</span><a href='{new}' class='mirror'>Download \u2197</a>{control}</div></main>")
            self.assertNotIn("newhost.example.test", self.mirrors(html))
        with self.subTest("a link the site does not repeat still ends the row"):
            self.assertLess(parted((KNOWN, NODES[1], new), "", before_last='<a href="/more">More</a>')[new], 70)

    def test_two_links_on_one_host_are_not_called_the_same_file(self) -> None:
        self.assertEqual(self.mirrors(row(NODES, VIKING, ("ViKinG", "https://vikingfile.com/f/Zx9DYyvx7w"))), {})

    def test_a_plain_label_beside_a_named_host_is_its_mirror(self) -> None:
        """playhub.net: "Direct link" goes to pixeldrain, "buzzheavier" to itself."""
        direct, buzz = ("Direct link", "https://pixeldrain.com/u/AbCdE2Fg"), ("buzzheavier", "https://buzzheavier.com/f/AB12cdeFgHI=")
        for links in ((direct, buzz), (buzz, direct)):
            with self.subTest(links):
                html = row(*links)
                self.assertEqual(self.mirrors(html), {"pixeldrain.com": "Direct link - pixeldrain.com", "buzzheavier.com": "buzzheavier"})
                best = next(item for item in ranked(html, URL) if item.is_best)
                self.assertEqual((best.host, best.mirrors), ("pixeldrain.com", [{"host": "buzzheavier.com", "url": buzz[1], "terms": host_terms("buzzheavier.com")}]))
                self.assertEqual(best.host_terms, host_terms("pixeldrain.com"))

    def test_other_files_on_known_hosts_are_not_mirrors(self) -> None:
        self.assertEqual(self.mirrors(row(("Crack only", "https://pixeldrain.com/u/AbCdE2Fg"), VIKING)), {})
        self.assertEqual(self.mirrors(row(("Windows", "https://pixeldrain.com/u/AbCdE2Fg"), ("macOS", VIKING[1]))), {})

    def test_mirrors_listed_by_file_name_or_in_parts_follow_the_same_order(self) -> None:
        hosts = ("rapidgator.net", "buzzheavier.com", "pixeldrain.com")
        for names in (("Sky.Harbor.v1.2.rar",), tuple(f"Sky.Harbor.v1.2.part{n}.rar" for n in (1, 2, 3))):
            with self.subTest(names):
                links = [(name, f"https://{host}/{n}Ab{n}cDe{n}/{name}") for host in hosts for n, name in enumerate(names)]
                found = ranked(row(*links), URL)
                self.assertEqual({item.host for item in found if item.is_best}, {"pixeldrain.com"})

    def test_the_star_avoids_quotas_and_hosts_that_are_cooling_down(self) -> None:
        self.assertEqual([item.host for item in ranked(row(NODES, AKIRA, VIKING), URL) if item.is_best], ["filekeeper.net"])
        busy = lambda host: CooldownStatus(host == "filekeeper.net", 60.0, "")
        with patch("engine.explore_mirror_choice.host_control.cooldown", side_effect=busy):
            self.assertEqual([item.host for item in ranked(row(NODES, AKIRA, VIKING), URL) if item.is_best], ["vikingfile.com"])


def protected(*hosts: str, base: str = "https://filecrypt.cc/Container/{}.html") -> str:
    """The links of one release on a release site: every address is the protector's."""
    links = "".join(f'<a class="dlhoster dlhoster-{host.split(".")[0]}" href="{base.format(f"6AEA24BA{n:02X}")}" rel="noopener" target="_blank"><img alt="{host}">'
                    f" <span>{host}</span></a>" for n, host in enumerate(hosts))
    return page("Among_Us_NSW-LiGHTFORCE", f"<main><h1>Among Us</h1><h3>Among_Us_NSW-LiGHTFORCE</h3><div>{links}</div></main>")


class ProtectedLinkTests(unittest.TestCase):
    URL = "https://links.example/among_us_nsw-lightforce/"
    HOSTS = ("1fichier.com", "ddownload.com", "rapidgator.net", "pixeldrain.com")

    def by_host(self, html: str) -> dict:
        return {item.mirror_host: item for item in ranked(html, self.URL) if item.mirrors}

    def test_the_label_names_the_host_behind_a_protector(self) -> None:
        found = self.by_host(protected(*self.HOSTS))
        self.assertEqual(set(found), set(self.HOSTS))
        self.assertEqual({(item.score, item.category) for item in found.values()}, {(found["1fichier.com"].score, "high_utility")})
        self.assertTrue(all(item.target_url.startswith("https://filecrypt.cc/Container/") for item in found.values()))
        self.assertEqual(sum(item.is_best for item in found.values()), 1)

    def test_a_host_we_do_not_recognise_is_listed_lower_and_never_starred(self) -> None:
        found = self.by_host(protected("uptobox.com", *self.HOSTS))
        self.assertEqual(found["uptobox.com"].category, "high_utility")
        self.assertLess(found["uptobox.com"].score, found["pixeldrain.com"].score)
        self.assertFalse(found["uptobox.com"].is_best)

    def test_the_sites_own_redirects_count_but_its_tag_pages_do_not(self) -> None:
        self.assertEqual(set(self.by_host(protected(*self.HOSTS, base="https://links.example/go/{}"))), set(self.HOSTS))
        tags = "".join(f'<a href="https://links.example/tag/{host.split(".")[0]}">{host}</a>' for host in self.HOSTS)
        self.assertEqual(self.by_host(page("Among Us", f"<main><h1>Among Us</h1><h3>Tags</h3>{tags}</main>")), {})

    def test_two_parts_on_one_host_are_not_mirrors(self) -> None:
        self.assertEqual(self.by_host(protected("rapidgator.net", "rapidgator.net")), {})


def buttons(*labels: str, off: str = "", call: str = "openCaptchaLinksModal(0, 9306, {})") -> str:
    """The buttons of one release on release.test."""
    made = "".join(f'<div><button class="w3-button" onclick="{call.format(n)}">{label}</button></div>' for n, label in enumerate(labels))
    dead = f'<div><button class="w3-button w3-dark-grey" disabled="">{off}</button></div>' if off else ""
    return page("The.Wolf.Among.Us.MULTi9-ElAmigos - Download", f"<h1>The Wolf Among Us</h1><h3>The.Wolf.Among.Us.MULTi9-ElAmigos</h3>{made}{dead}")


class HostButtonTests(unittest.TestCase):
    URL = "https://release.example/en/9306-the-wolf-among-us"
    LABELS = ("nzb (usenet)", "ddownload.com ddownload", "rapidgator.net rapidgator")

    def by_text(self, html: str) -> dict:
        return {item.text: item for item in ranked(html, self.URL)}

    def test_the_hosts_of_one_release_are_equal_mirrors(self) -> None:
        found = self.by_text(buttons(*self.LABELS))
        first, second = found[self.LABELS[1]], found[self.LABELS[2]]
        self.assertEqual((first.score, first.category), (second.score, "high_utility"))
        self.assertEqual(second.category, "high_utility")
        self.assertEqual([m["host"] for m in first.mirrors], ["rapidgator.net"])
        self.assertEqual([text for text, item in found.items() if item.is_best], [self.LABELS[1]])

    def test_usenet_is_listed_after_the_hosts_and_never_starred(self) -> None:
        for labels in (self.LABELS, self.LABELS[:2]):
            with self.subTest(labels):
                found = self.by_text(buttons(*labels))
                nzb = found[labels[0]]
                self.assertEqual((nzb.category, nzb.mirror_host, nzb.is_best), ("high_utility", "Usenet", False))
                self.assertLess(nzb.score, found[labels[1]].score)
                self.assertEqual(next(iter(found)), labels[1])

    def test_a_button_the_page_switched_off_is_no_mirror(self) -> None:
        found = self.by_text(buttons(*self.LABELS, off="gofile.io gofile"))
        self.assertEqual((found["gofile.io gofile"].category, found["gofile.io gofile"].followable), ("secondary", False))
        self.assertNotIn("gofile.io", [m["host"] for m in found[self.LABELS[1]].mirrors])

    def test_an_unknown_host_counts_but_offers_and_other_buttons_do_not(self) -> None:
        found = self.by_text(buttons(*self.LABELS, "newhost.example newhost", "Premium at fast.example", "discord.gg chat", "Comments", "patch.rar"))
        self.assertEqual({text for text, item in found.items() if item.mirrors}, {*self.LABELS, "newhost.example newhost"})

    def test_buttons_that_call_different_functions_are_not_grouped(self) -> None:
        html = buttons(self.LABELS[1]).replace("</body>", '<button onclick="other(1)">rapidgator.net rapidgator</button></body>')
        self.assertFalse(any(item.mirrors for item in self.by_text(html).values()))


class HelpPageTests(unittest.TestCase):
    def test_a_download_tutorial_stays_below_files_named_by_size(self) -> None:
        """a film site: the tutorial had the star, above six files labelled "1.04 GB"."""
        files = "".join(f'<div><div>Star.Kart.2026.{n}.720p.WEB-DL.mkv</div><a href="https://link.example/download/ABcdEFGhIjKlMNO7PqrStu{n}">{n}.04 GB</a></div>' for n in (1, 2, 7))
        items = ranked(page("Star Kart", f'<h1>Star Kart</h1><h3>Files</h3>{files}<aside><h3>How to Download?</h3>'
                            '<a href="https://games.example/how-to-download.html">Watch Download Tutorial</a></aside>'), URL)
        self.assertEqual({item.size_hint for item in items if item.category == "high_utility"}, {"1.04 GB", "2.04 GB", "7.04 GB"})
        self.assertFalse(any(item.is_best for item in items if "Tutorial" in item.text))

    def test_downloading_a_guide_is_not_a_help_page(self) -> None:
        for text, held in (("Watch Download Tutorial", True), ("How to download", True), ("Download User Guide", False), ("Download", False)):
            with self.subTest(text):
                self.assertEqual(is_help_page(MatrixElement(id="1", tag="a", text=text, target_url="https://games.example/x", host="games.example",
                                                            score=70, category="high_utility", is_shortlink=False, method="GET")), held)

    def test_help_never_beats_a_download(self) -> None:
        items = ranked(game(button(YARD) + button(DRIVE)), URL)
        self.assertFalse([item for item in items if "/help/" in item.target_url and (item.is_best or item.category == "high_utility")])
        pair = [link("app", 80, text="Download (1.4GB)"), link("help/install-on-windows", 30, text="Read the install help")]
        self.assertFalse(star_likely(pair, URL, says(1, is_file=False)))

    def test_a_guide_stays_when_there_is_no_download(self) -> None:
        pair = [link("about", 30), link("guide", 30, text="User Guide")]
        self.assertTrue(star_likely(pair, URL, says(1, is_file=False)))


if __name__ == "__main__":
    unittest.main()

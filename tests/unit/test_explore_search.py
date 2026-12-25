"""The going-back search: which page it opens, when it stops, and what it says about gates."""
import unittest

from engine.explore_search import PickUnavailable, find_file

SITE = "https://app.example.org"


def link(path: str, text: str = "", **extra) -> dict:
    return {"id": path, "target_url": SITE + path, "text": text, "followable": True, "file_kind": "other", **extra}


def fake_pick(chances: dict[str, float]):
    """Chances by path; a file's final chance is its link chance."""
    def pick(params: dict) -> dict:
        path = lambda u: u.removeprefix(SITE)
        return {
            "links": [{"chance": chances.get(path(l["url"]), 0.01), "is_file": l["url"].endswith((".zip", ".exe"))}
                      for l in params.get("links", [])],
            "files": [{"chance": chances.get(path(f["url"]), 0.01), "reasons": ["system_match"]} for f in params.get("files", [])],
            "none": 0.05,
        }
    return pick


class Site:
    def __init__(self, pages: dict[str, object]):
        self.pages, self.opened = pages, []

    def __call__(self, url: str, is_start: bool) -> dict:
        path = url.removeprefix(SITE)
        self.opened.append((path, is_start))
        page = self.pages[path]
        if isinstance(page, Exception):
            raise page
        return page if isinstance(page, dict) else {"url": url, "elements": page, "total_elements": len(page)}


def run(site: Site, chances: dict[str, float], **options) -> dict:
    return find_file("sample tool", SITE + "/", site, pick=fake_pick(chances), **options)


class ExploreSearchTests(unittest.TestCase):
    def test_goes_back_when_the_first_page_was_a_wrong_turn(self) -> None:
        site = Site({"/": [link("/blog"), link("/get")], "/blog": [link("/post")], "/get": [link("/tool.zip")]})
        out = run(site, {"/blog": 0.6, "/get": 0.5, "/post": 0.1, "/tool.zip": 0.95})
        self.assertEqual([p for p, _ in site.opened], ["/", "/blog", "/get"])
        self.assertEqual(out["elements"][0]["target_url"], SITE + "/tool.zip")
        self.assertEqual(out["elements"][0]["chance"], 0.95)
        self.assertEqual(out["elements"][0]["found_on"], SITE + "/get")
        self.assertEqual(out["pick"]["stopped"], "sure")

    def test_a_link_weight_decides_what_opens_but_the_page_is_told_to_the_picker(self) -> None:
        site = Site({"/": [link("/elsewhere"), link("/get")], "/get": [link("/tool.zip")]})
        plain, asked = fake_pick({"/elsewhere": 0.8, "/get": 0.5, "/tool.zip": 0.95}), []

        def pick(params: dict) -> dict:
            asked.extend(params.get("files", []))
            answer = plain(params)
            for given, seen in zip(answer["links"], params.get("links", [])):
                given["weight"] = 0.25 if seen["url"].endswith("/elsewhere") else 1.0
            return answer

        find_file("sample tool", SITE + "/", site, pick=pick)
        self.assertEqual([p for p, _ in site.opened], ["/", "/get"])
        self.assertEqual(asked[-1]["page"], SITE + "/get")

    def test_pages_beside_ones_already_opened_wait_their_turn(self) -> None:
        site = Site({"/": [link("/news/a"), link("/news/b"), link("/get/x")], "/news/a": [], "/news/b": [], "/get/x": []})
        run(site, {"/news/a": 0.5, "/news/b": 0.45, "/get/x": 0.4})
        self.assertEqual([p for p, _ in site.opened], ["/", "/news/a", "/get/x", "/news/b"])

    def test_offers_a_download_button_without_pressing_it(self) -> None:
        button = lambda text: {"id": "b", "tag": "button", "text": text, "target_url": "", "followable": True}
        site = Site({"/": [link("/get"), button("Subscribe")], "/get": [button("Free Download")]})
        out = run(site, {"/get": 0.5})
        self.assertEqual([p for p, _ in site.opened], ["/", "/get"])
        shown = [e for e in out["elements"] if e["id"] in out["pick"]["buttons"]]
        self.assertEqual([(e["text"], e["found_on"]) for e in shown], [("Free Download", SITE + "/get")])
        self.assertEqual(len({e["id"] for e in out["elements"]}), len(out["elements"]))

    def test_offers_no_button_beside_a_likely_file_or_for_anything_but_a_download(self) -> None:
        button = lambda text: {"id": text, "tag": "button", "text": text, "target_url": "", "followable": True}
        self.assertEqual(run(Site({"/": [button("Download"), link("/tool.zip")]}), {"/tool.zip": 0.7})["pick"]["buttons"], [])
        for text in ("Buy and download", "Subscribe", "", "Sign in to download", "Download Manager"):
            self.assertEqual(run(Site({"/": [button(text)]}), {})["pick"]["buttons"], [], text)

    def test_follows_continue_to_download_back_to_the_same_address(self) -> None:
        again = link("/get?seen=1", "Continue to download")
        site = Site({"/get": [again, link("/get?lang=de", "Deutsch")], "/get?seen=1": [again, link("/tool.zip")]})
        out = find_file("sample tool", SITE + "/get", site, pick=fake_pick({"/get?seen=1": 0.5, "/tool.zip": 0.95}))
        self.assertEqual([p for p, _ in site.opened], ["/get", "/get?seen=1"])
        self.assertEqual(out["pick"]["stopped"], "sure")

    def test_a_huge_page_keeps_its_file(self) -> None:
        site = Site({"/": [link(f"/post/{i}") for i in range(2000)] + [link("/tool.zip")]})
        self.assertEqual(run(site, {"/tool.zip": 0.95})["elements"][0]["target_url"], SITE + "/tool.zip")

    def test_only_the_start_page_may_solve_a_captcha(self) -> None:
        site = Site({"/": [link("/a")], "/a": [link("/b")], "/b": []})
        run(site, {"/a": 0.5, "/b": 0.5})
        self.assertEqual([start for _, start in site.opened], [True, False, False])

    def test_page_limit_and_no_page_opened_twice(self) -> None:
        pages = {f"/{i}": [link(f"/{i + 1}"), link("/")] for i in range(1, 30)}
        site = Site({"/": [link("/1")], **pages})
        out = run(site, {f"/{i}": 0.5 for i in range(30)}, max_pages=4)
        opened = [p for p, _ in site.opened]
        self.assertEqual(len(opened), 4)
        self.assertEqual(len(set(opened)), 4)
        self.assertEqual(out["pick"]["stopped"], "page_limit")

    def test_a_gate_is_reported_and_does_not_lower_the_chance(self) -> None:
        gate = {"url": SITE + "/get", "gated": True, "gate_type": "captcha_gate", "terminal_reason": "Verify",
                "verification_url": SITE + "/get", "elements": [link("/tool.zip")], "total_elements": 1}
        out = run(Site({"/": [link("/get")], "/get": gate}), {"/get": 0.8, "/tool.zip": 0.95})
        self.assertEqual(out["elements"][0]["chance"], 0.95)
        self.assertEqual([g["gate_type"] for g in out["pick"]["gates"]], ["captcha_gate"])

    def test_near_tie_puts_the_open_route_first_but_a_clear_winner_stays(self) -> None:
        def pages(gated_chance: float) -> dict:
            gate = {"gated": True, "gate_type": "login_gate", "elements": [link("/one.zip")]}
            site = Site({"/": [link("/in"), link("/two.zip")], "/in": gate})
            return run(site, {"/in": 0.8, "/one.zip": gated_chance, "/two.zip": 0.40})
        self.assertEqual(pages(0.42)["elements"][0]["id"], "/two.zip")
        self.assertEqual(pages(0.60)["elements"][0]["id"], "/one.zip")

    def test_a_failing_page_is_skipped(self) -> None:
        site = Site({"/": [link("/broken"), link("/get")], "/broken": RuntimeError("reset"), "/get": [link("/tool.zip")]})
        out = run(site, {"/broken": 0.7, "/get": 0.5, "/tool.zip": 0.95})
        self.assertEqual(out["elements"][0]["id"], "/tool.zip")

    def test_cancel_keeps_what_was_found(self) -> None:
        site = Site({"/": [link("/tool.zip"), link("/next")], "/next": []})
        out = run(site, {"/tool.zip": 0.5, "/next": 0.4}, cancelled=lambda: True)
        self.assertEqual(out["pick"]["stopped"], "cancelled")
        self.assertEqual(len(site.opened), 1)
        self.assertEqual(out["elements"][0]["chance"], 0.5)

    def test_time_limit(self) -> None:
        now = iter(range(0, 10_000, 60))
        site = Site({"/": [link("/1")], "/1": [link("/2")], "/2": [link("/3")], "/3": []})
        out = run(site, {"/1": 0.5, "/2": 0.5, "/3": 0.5}, clock=lambda: float(next(now)))
        self.assertEqual(out["pick"]["stopped"], "time_limit")

    def test_plugin_files_count_even_without_a_file_address(self) -> None:
        plugin = link("/d/abc", "Sample.iso", followable=False, filename_hint="Sample.iso", file_kind="disk_images", item_id="7")
        out = run(Site({"/": [plugin]}), {"/d/abc": 0.9})
        self.assertEqual(out["elements"][0]["id"], "/d/abc")
        self.assertEqual(out["pick"]["files"], 1)

    def test_every_part_of_an_archive_comes_back_as_one_choice(self) -> None:
        part = lambda n: link(f"/pack.part{n}.zip", is_multipart=True, multipart_base="pack", multipart_part=n)
        page = {"tier_used": "plugin:sample", "elements": [part(2), part(1), part(3)]}
        out = run(Site({"/": [link("/get")], "/get": page}), {"/get": 0.8, **{f"/pack.part{n}.zip": 0.9 for n in (1, 2, 3)}})
        parts = [e for e in out["elements"] if "chance" in e]
        self.assertEqual([p["multipart_part"] for p in parts], [1, 2, 3])
        self.assertEqual({p["chance"] for p in parts}, {0.9})
        self.assertEqual(out["pick"]["files"], 1)
        self.assertTrue(parts[0]["supported_site"])

    def test_picker_failure_reaches_the_caller(self) -> None:
        def broken(_params: dict) -> dict:
            raise PickUnavailable("core gone")
        with self.assertRaises(PickUnavailable):
            find_file("x", SITE + "/", Site({"/": [link("/a")]}), pick=broken)

    def test_a_redirect_copy_does_not_replace_the_direct_link(self) -> None:
        copy = link("/mirror/latest/download", followable=False, filename_hint="tool-x64.exe")
        for first, second in (([link("/files/tool-x64.exe")], [copy]), ([copy], [link("/files/tool-x64.exe")])):
            with self.subTest(first=first[0]["id"]):
                site = Site({"/": [*first, link("/more")], "/more": second})
                out = run(site, {"/files/tool-x64.exe": 0.4, "/mirror/latest/download": 0.8, "/more": 0.7})
                rated = [e["target_url"] for e in out["elements"] if "chance" in e]
                self.assertEqual(rated, [SITE + "/files/tool-x64.exe"])

    def test_archive_parts_come_from_one_host_only(self) -> None:
        parts = [link(f"/{host}/tool.part{i}.zip", is_multipart=True, multipart_base="tool", multipart_part=i, mirror_host=host)
                 for host, n in (("a.example", 1), ("b.example", 2)) for i in range(1, n + 1)]
        out = run(Site({"/": parts}), {})
        rated = [(e["mirror_host"], e["multipart_part"]) for e in out["elements"] if "chance" in e]
        self.assertEqual(rated, [("b.example", 1), ("b.example", 2)])
        self.assertEqual(out["elements"][0]["mirrors"], [{"host": "a.example", "parts": 1}])

    def test_mirrors_are_kept_and_other_builds_are_not_mirrors(self) -> None:
        main, mirror, arm = "/x64/Tool-2.10.exe", "/mirror/x64/Tool-2.10.exe", "/arm64/Tool-2.10.exe"
        out = run(Site({"/": [link(mirror), link(main), link(arm)]}), {main: 0.6, mirror: 0.5, arm: 0.2})
        rated = [e for e in out["elements"] if "chance" in e]
        self.assertEqual([e["target_url"] for e in rated], [SITE + main])
        self.assertEqual([m["url"] for m in rated[0]["mirrors"]], [SITE + mirror])
        self.assertIn(SITE + arm, [e["target_url"] for e in out["elements"][1:]])

    def test_a_gate_moves_a_mirror_back_without_changing_the_chance(self) -> None:
        file = "/get/Tool-2.10.exe"
        first = {"url": SITE + "/", "elements": [link(file), link("/more")], "gated": True, "gate_type": "captcha_gate"}
        other = {**link("/x"), "target_url": "https://cdn.example.net/Tool-2.10.exe"}
        out = run(Site({"/": first, "/more": [other]}), {file: 0.6, "/more": 0.5, "https://cdn.example.net/Tool-2.10.exe": 0.3})
        self.assertEqual(out["elements"][0]["target_url"], other["target_url"])
        self.assertEqual([m["url"] for m in out["elements"][0]["mirrors"]], [SITE + file])
        self.assertEqual(out["elements"][0]["chance"], 0.6)

    def test_ids_stay_unique_when_two_pages_share_one(self) -> None:
        site = Site({"/": [link("/get"), {**link("/other"), "id": "e1"}], "/get": [{**link("/tool.zip"), "id": "e1"}]})
        ids = [e["id"] for e in run(site, {"/get": 0.5, "/tool.zip": 0.95})["elements"]]
        self.assertEqual(len(ids), len(set(ids)))


if __name__ == "__main__":
    unittest.main()

"""Redirect pages that carry their target, "Generate link" pages, and rows named after their section."""
import base64
import codecs
import json
import unittest
from unittest import mock

from engine.carried_address import ask_again, asks_for_clicks, carried_address
from engine.dom_cleaner import CleanedElement
from engine.element_scorer import MatrixElement
from engine.explore_row_names import name_rows_by_section
from engine.generated_link import generated_link
from engine.http_client import HttpResponseAdapter

HERE = "https://go.example.net/?id=1"


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def redirect(packed: str, body: str = "Redirecting ..") -> str:
    return (f"<html><head><title>Redirecting</title></head><body>{body}<script>s('o','{packed}',180);"
            "setTimeout(()=>window.location.href='https://go.example.net/wait/', 2000);</script></body></html>")


def packed(*addresses: str) -> str:
    data = json.dumps({"w": 10, "l": "https://go.example.net/wait/", **{f"o{n}": b64(a) for n, a in enumerate(addresses)}})
    return b64(b64(codecs.encode(b64(data), "rot13")))


class CarriedAddress(unittest.TestCase):
    def test_reads_through_every_layer(self):
        self.assertEqual(carried_address(redirect(packed("https://files.example.org/drive/abc")), HERE), "https://files.example.org/drive/abc")
        self.assertEqual(carried_address(redirect(b64("https://files.example.org/drive/abcdefgh")), HERE), "https://files.example.org/drive/abcdefgh")

    def test_stays_out_of(self):
        target = packed("https://files.example.org/drive/abc")
        cases = {
            "two possible targets": redirect(packed("https://files.example.org/a", "https://other.example.com/b")),
            "only its own site": redirect(packed("https://go.example.net/next")),
            "a local address": redirect(packed("http://127.0.0.1/admin")),
            "unreadable data": redirect("A" * 80),
            "a page with links": redirect(target, '<a href="/file">File</a>'),
            "a page to read": redirect(target, "word " * 100),
            "no redirect": redirect(target).replace("location", "place"),
        }
        for what, html in cases.items():
            with self.subTest(what):
                self.assertIsNone(carried_address(html, HERE))

    def test_asks_again_for_a_page_the_browser_left(self):
        page = HttpResponseAdapter(redirect(packed("https://files.example.org/drive/abc")).encode(), 200, HERE, {})
        with mock.patch("engine.http_client.request", return_value=page):
            self.assertEqual(ask_again(HERE, {}), "https://files.example.org/drive/abc")
        with mock.patch("engine.http_client.request", side_effect=OSError("offline")):
            self.assertIsNone(ask_again(HERE, {}))

    def test_advert_page(self):
        page = '<h4>Please Click On Continue Button to Verify Yourself</h4><a href="{}">{}</a>'
        self.assertTrue(asks_for_clicks(page.format("javascript:void(0)", "Click To Continue")))
        self.assertFalse(asks_for_clicks(page.format("https://files.example.org/x", "Click To Continue")))
        self.assertFalse(asks_for_clicks(page.format("#top", "Continue reading the article")))
        self.assertFalse(asks_for_clicks('<a href="#">Continue</a> Next chapter'))
        self.assertFalse(asks_for_clicks("<p>Please wait</p><button>Continue</button>"))


class GeneratedLink(unittest.TestCase):
    def link(self, text, url="https://files.example.org/make?id=1"):
        return CleanedElement(tag="a", text=text, target_url=url)

    def test_the_only_way_on(self):
        page = [self.link("Login", "https://files.example.org/login"), self.link("Generate Direct Download Link")]
        self.assertEqual(generated_link(page, "Some.Film.2026.1080p.mkv", HERE), "https://files.example.org/make?id=1")

    def test_stays_out_of(self):
        make, title = self.link("Generate Direct Download Link"), "Some.Film.2026.1080p.mkv"
        cases = {
            "a page not named after a file": ([make], "Link generator"),
            "a file is already there": ([make, self.link("Get", "https://cdn.example.org/Some.Film.mkv?x=1")], title),
            "two of them": ([make, self.link("Generate link", "https://files.example.org/make?id=2")], title),
            "another label": ([self.link("How to generate a download link")], title),
        }
        for what, (elements, name) in cases.items():
            with self.subTest(what):
                self.assertIsNone(generated_link(elements, name, HERE))


class RowNames(unittest.TestCase):
    def test_a_signed_address_says_what_its_file_is_called(self):
        signed = "https://bucket.example/hub/586952b4?X-Amz-Date=1&response-content-disposition=attachment%3B%20filename%3D%22A.Film.mkv%22&X=2"
        item = MatrixElement(id="1", tag="a", text="Download", target_url=signed, host="x", score=50, category="candidate", filename_hint="22A.Film.mkv")
        name_rows_by_section("", "https://site.example/post", [item], [])
        self.assertEqual(item.filename_hint, "A.Film.mkv")

    def rows(self, html, *links, tag="a"):
        items = [MatrixElement(id=str(n), tag=tag, text=text, target_url=url, host="x", score=50, category="candidate") for n, (text, url) in enumerate(links)]
        name_rows_by_section(html, "https://site.example/post", items, [])
        return [(item.text, item.size_hint) for item in items]

    def test_named_after_the_file_in_the_block(self):
        block = '<div><b>27.07 GB</b><p>A.Film.2026.{0}.WEB.H.264-Grp.mkv</p><a href="/go?{0}">Download Host</a><a href="/two?{0}">Get Other</a></div>'
        rows = self.rows("<body>" + block.format("2160p") + block.format("1080p") + "</body>",
                         ("Download Host", "https://site.example/go?2160p"), ("Download Host", "https://site.example/go?1080p"))
        self.assertEqual(rows, [("Download Host - 2160p", "27.07 GB"), ("Download Host - 1080p", "27.07 GB")])

    def test_size_only_rows_lose_no_size(self):
        block = '<div><p>A.Film.2026.{0}.WEB-DL.AAC5.1.mkv</p><a href="/{0}">{1}</a></div>'
        rows = self.rows("<body>" + block.format("720p", "1.04 GB") + block.format("1080p", "2.57 GB") + "</body>",
                         ("1.04 GB", "https://site.example/720p"), ("2.57 GB", "https://site.example/1080p"))
        self.assertEqual(rows, [("720p", "1.04 GB"), ("1080p", "2.57 GB")])

    def test_left_alone(self):
        plain = '<body><div><p>Some words</p><a href="/1">Download</a></div><div><p>Other words</p><a href="/2">Download</a></div></body>'
        links = [("Download", "https://site.example/1"), ("Download", "https://site.example/2")]
        self.assertEqual([text for text, _ in self.rows(plain, *links)], ["Download", "Download"])
        named = plain.replace("Some words", "A.Film.720p.mkv").replace("Other words", "A.Film.1080p.mkv")
        self.assertEqual([text for text, _ in self.rows(named, *links)], ["Download - 720p", "Download - 1080p"])
        self.assertEqual([text for text, _ in self.rows(named, *links, tag="button")], ["Download", "Download"])
        self.assertEqual([text for text, _ in self.rows(named, links[0], ("Read more", links[1][1]))], ["Download", "Read more"])


if __name__ == "__main__":
    unittest.main()

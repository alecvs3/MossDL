"""Which links name the same download. A wrong match is worse than a missed one."""
import unittest

from engine.download_key import download_key

FILE = "https://files.example/get/Tool-1.2.zip"
VIDEO = "https://www.youtube.com/watch?v=AbCdEfGhIjK"
SAME = [
    (FILE, "http://files.example/get/Tool-1.2.zip"),
    (FILE, "https://www.Files.Example:443/get/Tool-1.2.zip"),
    (FILE, FILE + "?utm_source=mail"),
    (FILE, FILE + "#top"),
    ("https://files.example/page", "https://files.example/page/"),
    ("https://files.example/page", "https://files.example/page#downloads"),
    ("https://bucket.example/a.zip?X-Amz-Date=1&X-Amz-Signature=aa", "https://bucket.example/a.zip?X-Amz-Date=2&X-Amz-Signature=bb"),
    ("https://cdn.example/a.zip?Expires=1&Signature=a&Key-Pair-Id=K", "https://cdn.example/a.zip?Expires=2&Signature=b&Key-Pair-Id=K"),
    ("https://pixeldrain.com/u/madeup01", "https://pixeldrain.com/api/file/madeup01?download"),
    ("https://rapidgator.net/file/" + "a" * 32, "https://rg.to/file/" + "a" * 32 + "/Tool.zip.html"),
    (VIDEO, "https://youtu.be/AbCdEfGhIjK?t=30"),
    ("https://drive.google.com/file/d/MadeUp_1/view?usp=sharing", "https://drive.google.com/uc?id=MadeUp_1&export=download"),
]
DIFFERENT = [
    (FILE, FILE.replace("Tool", "tool")),
    ("https://files.example/get?id=Ab", "https://files.example/get?id=ab"),
    ("https://files.example/get?token=one", "https://files.example/get?token=two"),
    ("https://files.example/get?id=1", "https://files.example/get?id=2"),
    (FILE, "https://files.example:8443/get/Tool-1.2.zip"),
    (FILE, "https://cdn.files.example/get/Tool-1.2.zip"),
    ("https://files.example/app#/file/1", "https://files.example/app#/file/2"),
    ("https://files.example/gallery#item=1", "https://files.example/gallery#item=2"),
    ("https://mega.nz/file/abc#" + "k" * 43, "https://mega.nz/file/abc#" + "j" * 43),
    ("http://127.0.0.1/a.zip", "https://127.0.0.1/a.zip"),
    ("http://nas/a.zip", "https://nas/a.zip"),
    ("https://pixeldrain.com/u/madeup01", "https://pixeldrain.com/u/MADEUP01"),
    ("https://pixeldrain.com/u/madeup01", "https://pixeldrain.com/l/madeup01"),
    (VIDEO, VIDEO + "&list=PLmadeup"),
    (VIDEO, "https://www.youtube.com/watch?v=AbCdEfGhIjk"),
]


class DownloadKeyTests(unittest.TestCase):
    def test_link_variants_have_one_key(self):
        for one, other in SAME:
            self.assertEqual(download_key(one), download_key(other), (one, other))

    def test_links_that_may_differ_have_two(self):
        for one, other in DIFFERENT:
            self.assertNotEqual(download_key(one), download_key(other), (one, other))


if __name__ == "__main__":
    unittest.main()

import unittest

from engine.encrypted_paste import is_encrypted_paste


class Addresses(unittest.TestCase):
    def test_only_a_paste_with_its_key(self):
        key = "7Qm" * 14 + "xZ"
        for url in (f"https://paste.example.test/?0123456789abcdef#{key}", f"https://example.test/bin/?0123456789abcdef#{key}"):
            self.assertTrue(is_encrypted_paste(url), url)
        for url in ("https://paste.example.test/?0123456789abcdef", f"https://example.test/page#{key}", "https://example.test/?p=12#top",
                    f"https://example.test/?0123456789abcdef#-{key}"):
            self.assertFalse(is_encrypted_paste(url), url)


if __name__ == "__main__":
    unittest.main()

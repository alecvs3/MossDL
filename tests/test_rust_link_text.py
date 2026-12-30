"""Python's half of `control_plane/link_text.rs`: both sides find the same links in a text."""
import json
import unittest
from pathlib import Path

from engine.linkgrabber import extract_urls

CASES = Path(__file__).parents[1] / "src-tauri/crates/control-plane/tests/cases/link_text.json"


class LinkTextCases(unittest.TestCase):
    def test_python_finds_the_same_links(self):
        for case in json.loads(CASES.read_text(encoding="utf-8")):
            with self.subTest(case["text"]):
                self.assertEqual(extract_urls(case["text"]), case["links"])


if __name__ == "__main__":
    unittest.main()

"""One file type table for Python, Rust and the UI (engine/file_types.json)."""
from __future__ import annotations

import json
import unittest
from pathlib import Path

from engine import file_types as types
from engine import title_scorer
from engine.content_disposition import filename_from_disposition
from engine.file_classifier import DEFAULT_CATEGORIES, classify_file

ROOT = Path(__file__).resolve().parents[1]


class FileTypeTests(unittest.TestCase):
    def test_shared_cases(self) -> None:
        # src-tauri/crates/file-types runs the same file.
        for case in json.loads((ROOT / "tests" / "file_type_cases.json").read_text(encoding="utf-8")):
            with self.subTest(case=case):
                got = classify_file(mime=case.get("mime"), filename=case.get("filename"),
                                    source_url=case.get("url"), link_hints=case.get("hints", False))
                self.assertEqual(got.category, case["kind"])

    def test_table_is_consistent(self) -> None:
        table = types.load_file_types()
        words = [w for names in table["categories"].values() for w in names.split()]
        self.assertEqual(sorted(words), sorted(set(words)), "an extension is listed twice")
        self.assertLessEqual(set(table["categories"]), set(DEFAULT_CATEGORIES))
        self.assertEqual({v for v in table["mime"].values() if v not in types.EXTENSIONS}, set())
        self.assertFalse(types.WEB_PAGE_EXTENSIONS & set(types.EXTENSIONS))

    def test_suffix_for_a_nameless_file(self) -> None:
        self.assertEqual(types.extension_for_mime("application/vnd.rar"), ".rar")
        self.assertEqual(types.extension_for_mime("image/jpeg; q=1"), ".jpg")
        for risky in ("application/x-msdownload", "application/java-archive", "application/octet-stream", None):
            self.assertEqual(types.extension_for_mime(risky), "")

    def test_names_taken_from_links(self) -> None:
        for name, mime, expected in (
            ("v1.2.3", "application/zip", "v1.2.3.zip"), ("get.php", "application/zip", "get.zip"),
            ("a.apk", "application/zip", "a.apk"), ("a.weird", "application/zip", "a.weird"),
            ("get.php", "application/x-msdownload", "get.php"), ("README", "text/plain", "README"),
        ):
            self.assertEqual(types.with_suffix(name, mime), expected, name)

    def test_file_links(self) -> None:
        for url in ("https://h.test/a.rar", "https://h.test/a.heic", "https://h.test/a.7z.0001", "https://h.test/g.nsp"):
            self.assertTrue(types.is_file_link(url), url)
        for url in ("https://h.test/a.html", "https://h.test/three.js", "https://h.test/README.md",
                    "https://h.test/release/1.2.3", "https://site.zip/", "https://h.test/character.ai"):
            self.assertFalse(types.is_file_link(url), url)

    def test_content_disposition(self) -> None:
        for header, expected in (
            ("attachment; filename*=ISO-8859-1''na%EFve.zip", "na\u00efve.zip"),
            ('attachment; filename="x.zip"; filename*=UTF-8\'\'%E2%82%AC.zip', "\u20ac.zip"),
            ('attachment; filename="a;b.zip"', "a;b.zip"),
            ("attachment; filename*=UTF-8'en'a.zip", "a.zip"),
            ('attachment; filename*=UTF-8\'\'"a.zip"', "a.zip"),
            ("attachment; filename=a b.zip", "a b.zip"),
            (r'attachment; filename="..\..\evil.zip"', "evil.zip"),
            ('attachment; filename="caf\u00c3\u00a9.zip"', "caf\u00e9.zip"),
            ('attachment; filename="=?UTF-8?B?Y2Fmw6kuemlw?="', "caf\u00e9.zip"),
            ('attachment; filename="a%20b.zip"', "a b.zip"),
            ("inline", None), ("", None), (None, None),
        ):
            self.assertEqual(filename_from_disposition(header), expected, header)

    def test_server_name_replaces_only_a_guess(self) -> None:
        better = title_scorer.server_name_is_better
        self.assertTrue(better("get.php", "Real Name.zip", "https://h.test/get.php?id=1"))
        self.assertTrue(better("file.bin", "Real Name.zip", "https://h.test/download/file.bin"))
        self.assertFalse(better("My name.zip", "Real Name.zip", "https://h.test/get.php?id=1"))
        self.assertFalse(better("Game.zip", "download", "https://h.test/Game.zip"))

    def test_a_given_name_with_a_newer_suffix_wins(self) -> None:
        cands = [title_scorer.TitleCandidate("Holiday photos.heic", "provider"),
                 *title_scorer.extract_url_candidates("https://h.test/Real.zip")]
        self.assertEqual(title_scorer.best_title(cands), "Holiday photos.heic")


if __name__ == "__main__":
    unittest.main()

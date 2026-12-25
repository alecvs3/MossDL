"""Naming a finished file after its content (engine/file_sniff.py)."""
from __future__ import annotations

import gzip
import io
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path

from engine.file_sniff import missing_suffix, named_by_content, suffix_from_head


def _zip(*names: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name in names:
            archive.writestr(name, "application/epub+zip" if name == "mimetype" else "x")
    return out.getvalue()


def _tar() -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as archive:
        archive.addfile(tarfile.TarInfo("a.txt"))
    return out.getvalue()


class FileSniffTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def _file(self, name: str, data: bytes) -> Path:
        path = self.root / name
        path.write_bytes(data)
        return path

    def test_suffix_from_content(self) -> None:
        for data, expected in (
            (_zip("a.txt"), ".zip"), (_zip("mimetype", "OEBPS/a"), ".epub"),
            (_zip("[Content_Types].xml", "word/document.xml"), ".docx"),
            (_zip("AndroidManifest.xml", "META-INF/MANIFEST.MF"), ".apk"),
            (_zip("META-INF/MANIFEST.MF", "A.class"), ""),
            (_tar(), ".tar"), (gzip.compress(_tar()), ".tar.gz"), (gzip.compress(b"text"), ".gz"),
            (b"\0" * 32769 + b"CD001", ".iso"), (b"\0\0\0\x18ftypM4B ", ".m4b"), (b"RIFF\0\0\0\0WEBP", ".webp"),
            (b"MZ\x90\0", ""), (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", ""), (b"plain text", ""), (b"", ""),
        ):
            with self.subTest(expected=expected, start=data[:12]):
                self.assertEqual(missing_suffix(self._file("dl", data)), expected)

    def test_a_name_with_a_type_is_left_alone(self) -> None:
        for name in ("a.jpg", "a.bin", "a.rar.001", "a.py"):
            self.assertEqual(missing_suffix(self._file(name, b"%PDF-1.7")), "", name)

    def test_rename_never_overwrites(self) -> None:
        self._file("get.pdf", b"someone else's")
        path = self._file("get.php", b"%PDF-1.7")
        self.assertEqual(named_by_content(path), path)
        self.assertEqual(named_by_content(self._file("v1.2", b"%PDF-1.7")).name, "v1.2.pdf")

    def test_damaged_data(self) -> None:
        for head in (b"\x1f\x8b\x08", b"BZh9", b"\xfd7zXZ\0", b"PK\x03\x04", b"RIFF"):
            suffix_from_head(head)
        self.assertEqual(missing_suffix(self._file("cut", b"PK\x03\x04cut short")), ".zip")


if __name__ == "__main__":
    unittest.main()

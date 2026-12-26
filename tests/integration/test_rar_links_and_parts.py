"""RAR sets made by WinRAR: equal files stored once, and a set with a missing part."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
import zlib
from pathlib import Path

from engine.archive_backend import find_archive_worker

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "archives"

# MossDL reads these itself, so no installed 7-Zip may help it here.
NO_SEVEN_ZIP = dict.fromkeys(("PATH", "ProgramFiles", "ProgramW6432", "ProgramFiles(x86)", "MOSSDL_7ZIP"), "")


def _vint(value: int) -> bytes:
    out = b""
    while value > 127:
        out, value = out + bytes([value & 127 | 128]), value >> 7
    return out + bytes([value])


def _block(body: bytes, data: bytes = b"") -> bytes:
    """A RAR 5 header with its checksum, and the data after it."""
    sized = _vint(len(body)) + body
    return zlib.crc32(sized).to_bytes(4, "little") + sized + data


def _member(name: str, data: bytes = b"", link: tuple[int, str] | None = None) -> bytes:
    """An uncompressed file, or a link of a RAR 5 kind (1-3 symbolic, 4 hard link, 5 copy)."""
    extra = b""
    if link:
        target = link[1].encode()
        record = b"\x05" + _vint(link[0]) + b"\x00" + _vint(len(target)) + target
        extra = _vint(len(record)) + record
    stored = name.encode()
    body = b"\x02" + _vint(3 if extra else 2) + (_vint(len(extra)) if extra else b"") + _vint(len(data))
    body += b"\x04" + _vint(len(data)) + b"\x20" + zlib.crc32(data).to_bytes(4, "little") + b"\x00\x00"
    return _block(body + _vint(len(stored)) + stored + extra, data)


class RarLinksAndParts(unittest.TestCase):
    def setUp(self) -> None:
        self.worker = find_archive_worker()
        if self.worker is None:
            self.skipTest("archive-worker is not built")
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def _extract(self, archive: Path, password: str | None = None, env: dict | None = None) -> dict:
        params = {"path": str(archive), "output_directory": str(self.root / "out"), "password": password}
        request = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "extract", "params": params})
        done = subprocess.run([str(self.worker)], input=request + "\n", capture_output=True, text=True,
                              encoding="utf-8", timeout=30, env={**os.environ, **(env or {})})
        self.assertNotIn(password or "\0", done.stderr)
        self.tool_said = done.stderr
        return next(m for m in map(json.loads, done.stdout.splitlines()) if m.get("id") == 1)

    def _made(self, *members: bytes) -> Path:
        path = self.root / "made.rar"
        path.write_bytes(b"Rar!\x1a\x07\x01\x00" + _block(b"\x01\x00\x00") + b"".join(members) + _block(b"\x05\x00\x00"))
        return path

    def test_files_stored_as_links_are_all_restored(self) -> None:
        reply = self._extract(FIXTURES / "linked.rar", "geheim ü1", NO_SEVEN_ZIP)
        self.assertIsNone(reply["error"], self.tool_said)
        expected = "".join(f"{n}\n" for n in range(1, 401)).encode()
        for name in ("one.txt", "two.txt", "three.txt"):
            self.assertEqual((self.root / "out" / name).read_bytes(), expected, name)

    def test_links_between_the_files_of_a_solid_archive_are_restored(self) -> None:
        reply = self._extract(FIXTURES / "linked_solid.rar", None, NO_SEVEN_ZIP)
        self.assertIsNone(reply["error"], self.tool_said)
        out = self.root / "out"
        first, last = (f"{word} text\n".encode() * 200 for word in ("first", "last"))
        self.assertEqual({p.relative_to(out).as_posix(): p.read_bytes() for p in out.rglob("*") if p.is_file()},
                         {"a.txt": first, "b copy.txt": first, "sub/c hard.txt": first, "z.txt": last})

    def test_only_copies_of_files_in_the_archive_are_written(self) -> None:
        data = _member("dir/a.txt", b"hello")
        for kind in (4, 5):
            with self.subTest(kind=kind):
                made = self._made(_member("c.txt", link=(kind, "b.txt")), data, _member("b.txt", link=(kind, "dir/a.txt")))
                self.assertIsNone(self._extract(made, None, NO_SEVEN_ZIP)["error"], self.tool_said)
                self.assertEqual([(self.root / "out" / name).read_bytes() for name in ("b.txt", "c.txt")], [b"hello"] * 2)
                shutil.rmtree(self.root / "out")
        outside = self.root / "outside.txt"
        outside.write_bytes(b"private")
        refused = [(kind, "dir/a.txt") for kind in (1, 2, 3, 6)]
        refused += [(kind, target) for kind in (4, 5) for target in ("../outside.txt", str(outside), "missing.txt", "dir", "b.txt", "")]
        for link in refused:
            with self.subTest(link=link):
                error = self._extract(self._made(data, _member("b.txt", link=link)), None, NO_SEVEN_ZIP)["error"]
                self.assertIn("symlink archive entry rejected", (error or {}).get("message", ""))
                self.assertFalse((self.root / "out" / "b.txt").exists())

    def test_a_wrong_password_is_reported_as_such(self) -> None:
        self.assertEqual(self._extract(FIXTURES / "linked.rar", "falsch", NO_SEVEN_ZIP)["error"]["code"], "ARCHIVE_WRONG_PASSWORD")

    def test_a_missing_part_is_named_as_the_reason(self) -> None:
        for part in FIXTURES.glob("parts.part*.rar"):
            if "part2" not in part.name:
                shutil.copy(part, self.root)
        error = self._extract(self.root / "parts.part1.rar")["error"]
        self.assertIn("a part of this archive is missing", error["message"])


if __name__ == "__main__":
    unittest.main()

"""RAR sets made by WinRAR: equal files stored once, and a set with a missing part."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from engine.archive_backend import find_archive_worker

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "archives"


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
        return next(m for m in map(json.loads, done.stdout.splitlines()) if m.get("id") == 1)

    def _has_seven_zip(self) -> bool:
        done = subprocess.run([str(self.worker), "--seven-zip-path"], capture_output=True, text=True, timeout=30)
        return done.stdout.strip() not in ("", "null")

    def test_files_stored_as_links_are_all_restored(self) -> None:
        if not self._has_seven_zip():
            self.skipTest("7-Zip is not installed")
        reply = self._extract(FIXTURES / "linked.rar", "geheim ü1")
        self.assertIsNone(reply["error"])
        expected = "".join(f"{n}\n" for n in range(1, 401)).encode()
        for name in ("one.txt", "two.txt", "three.txt"):
            self.assertEqual((self.root / "out" / name).read_bytes(), expected, name)

    def test_a_wrong_password_is_reported_as_such(self) -> None:
        self.assertEqual(self._extract(FIXTURES / "linked.rar", "falsch")["error"]["code"], "ARCHIVE_WRONG_PASSWORD")

    def test_a_missing_part_is_named_as_the_reason(self) -> None:
        for part in FIXTURES.glob("parts.part*.rar"):
            if "part2" not in part.name:
                shutil.copy(part, self.root)
        error = self._extract(self.root / "parts.part1.rar")["error"]
        self.assertIn("a part of this archive is missing", error["message"])


if __name__ == "__main__":
    unittest.main()

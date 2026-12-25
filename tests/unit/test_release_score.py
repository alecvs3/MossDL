import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from benchmark.explore_corpus import release_score
from engine.rust_session import session

PAGE = """<html><head><title>Zorblat 3.1</title></head><body><main><h1>Zorblat 3.1</h1>
<a href="https://pixeldrain.com/u/zorblatsecret">Download Zorblat</a>
<a href="https://ads.quuxvert.example/zorblat">Download Now</a></main></body></html>"""
PRIVATE = ("zorblat", "quuxvert", "pixeldrain", "fnord")
RUN = ("import sys; from pathlib import Path; from benchmark.explore_corpus import release_score as s\n"
       "if __name__ == '__main__':\n"
       "    s.gate.OUT = Path(sys.argv[1]); sys.exit(s.main([sys.argv[2], '--workers', '1']))")


def _write(root: Path, half: str, name: str, right: str) -> None:
    folder = root / release_score.folder(half) / name
    folder.mkdir(parents=True)
    (folder / "page.html").write_text(PAGE, encoding="utf-8")
    case = {"url": "https://fnord-releases.example/zorblat", "right": right, "wrong": "quuxvert"}
    (folder / "case.json").write_text(json.dumps(case), encoding="utf-8")


class TotalsTest(unittest.TestCase):
    def test_counts(self):
        page = {"first": True, "has_right": True, "right_shown": ["a"], "wrong_shown": ["b"], "total": 2,
                "star": "a", "star_right": True}
        t = release_score.totals({"one": page, "two": None})
        self.assertEqual((t["pages"], t["failed_to_run"], t["right_first"], t["right_links"], t["right_links_shown"]),
                         (2, 1, 1, 2, 1))
        self.assertEqual((t["page_share_sum"], t["wrong_links_shown"], t["starred_right"]), (0.5, 1, 1))


@unittest.skipUnless(session().available(), "transfer-core is not built")
class HiddenLeaksNothingTest(unittest.TestCase):
    def _run(self, root: str, half: str):
        done = subprocess.run([sys.executable, "-c", RUN, root, half], cwd=release_score.gate.ROOT,
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
        saved = (Path(root) / "release_scores.jsonl").read_text(encoding="utf-8")
        return done, (done.stdout + done.stderr + saved).lower()

    def test_hidden_prints_and_saves_totals_only(self):
        with tempfile.TemporaryDirectory() as root:
            _write(Path(root), "hidden", "zorblat-good", "pixeldrain")
            _write(Path(root), "hidden", "zorblat-broken", "zorblat(")  # a bad label raises with its own text
            done, everything = self._run(root, "hidden")
            self.assertIn("2 pages, 1 failed to run", done.stdout, done.stderr)
            for word in PRIVATE:
                self.assertNotIn(word, everything)

    def test_own_pages_halves_follow_the_same_rules(self):
        with tempfile.TemporaryDirectory() as root:
            _write(Path(root), "own_hidden", "zorblat-good", "pixeldrain")
            done, everything = self._run(root, "own_hidden")
            self.assertIn("own_hidden: 1 pages", done.stdout, done.stderr)
            for word in PRIVATE:
                self.assertNotIn(word, everything)
            _write(Path(root), "own_open", "zorblat-page", "nothing-matches-this")
            self.assertIn("zorblat-page", self._run(root, "own_open")[0].stdout)

    def test_open_names_the_failing_page(self):
        with tempfile.TemporaryDirectory() as root:
            _write(Path(root), "open", "zorblat-page", "nothing-matches-this")
            done, _ = self._run(root, "open")
            self.assertIn("zorblat-page", done.stdout, done.stderr)


if __name__ == "__main__":
    unittest.main()

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from benchmark.explore_corpus import own_pages
from benchmark.explore_corpus.own_scrub import scrub_html, scrub_json

PAGE = """<html><head><meta name="csrf-token" content="SECRET-meta"></head><body>
<input type="hidden" name="state" value="SECRET-hidden">
<script>var authToken = "SECRET-script"; document.cookie = "a=SECRET-cookie";</script>
<a href="https://pixeldrain.com/u/abc123">Download</a>
<a href="https://gofile.io/d/xyz789?token=SECRET-query&id=7">Mirror</a>
<p>fnord@quuxvert.example</p></body></html>"""


def _trace(root: Path, name: str, url: str, finished: bool = True) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "step_00_static.html").write_text(PAGE, encoding="utf-8")
    manifest = {"start_url": url, "final_url": url, "finished_at": "2000-01-01T00:00:00Z" if finished else None,
                "extra": {"cookies": "SECRET-extra", "headers": {"Authorization": "SECRET-header"}},
                "steps": [{"step": 0, "url": url, "html_file": "step_00_static.html"}]}
    (folder / "trace.json").write_text(json.dumps(manifest), encoding="utf-8")
    return folder


class ScrubTest(unittest.TestCase):
    def test_secrets_go_and_links_stay(self):
        cleaned = scrub_html(PAGE)
        self.assertNotIn("SECRET", cleaned)
        self.assertNotIn("fnord@", cleaned)
        self.assertIn("https://pixeldrain.com/u/abc123", cleaned)
        self.assertIn("https://gofile.io/d/xyz789?token=REDACTED&id=7", cleaned)

    def test_secret_keys_are_dropped_from_json(self):
        self.assertEqual(scrub_json({"cookie": "x", "a": [{"access_token": "y", "b": 1}]}), {"a": [{"b": 1}]})


class SplitTest(unittest.TestCase):
    def test_a_tuned_site_is_always_open_and_others_fall_in_both_halves(self):
        self.assertEqual(own_pages.site("https://www.sub.zorblat.co.uk/x"), "zorblat")
        self.assertEqual(own_pages.site("http://127.0.0.1:8000/"), "")
        names = [f"made-up-{n}" for n in range(40)]
        self.assertEqual({own_pages.half_of(name, set()) for name in names}, {"own_open", "own_hidden"})
        self.assertEqual({own_pages.half_of(name, set(names)) for name in names}, {"own_open"})


class CollectTest(unittest.TestCase):
    def test_copies_finished_traces_once_without_secrets_or_names(self):
        with tempfile.TemporaryDirectory() as temp:
            source, out = Path(temp) / "traces", Path(temp) / "out"
            _trace(source, "t1", "https://zorblat.example/a")
            _trace(source, "t2", "https://quuxvert.example/a")
            _trace(source, "t3", "https://fnord.example/a", finished=False)
            before = {p: p.read_bytes() for p in source.rglob("*") if p.is_file()}
            said = io.StringIO()
            with contextlib.redirect_stdout(said):
                first = own_pages.collect(source, out, tuned={"zorblat"})
                again = own_pages.collect(source, out, tuned={"zorblat"})
            self.assertEqual((first["tuned"], first["untuned"], first["several_hosts"]), (1, 1, 2))
            self.assertEqual((again["tuned"], again["untuned"]), (0, 0))
            self.assertEqual(said.getvalue(), "")
            kept = [p for p in (out / "own_new").rglob("*") if p.is_file()]
            self.assertEqual(len(kept), 4)
            for path in kept:
                self.assertNotIn("SECRET", path.read_text(encoding="utf-8"))
            self.assertEqual({p: p.read_bytes() for p in source.rglob("*") if p.is_file()}, before)

    def test_label_writes_a_case_the_scorer_reads(self):
        with tempfile.TemporaryDirectory() as temp:
            trace = _trace(Path(temp) / "traces", "t1", "https://zorblat.example/a")
            half = own_pages.label(trace, Path(temp), "pixeldrain", "", tuned={"zorblat"})
            self.assertEqual(half, "own_open")
            case = next((Path(temp) / half).glob("*/case.json"))
            self.assertEqual(json.loads(case.read_text(encoding="utf-8"))["right"], "pixeldrain")
            self.assertTrue((case.parent / "page.html").is_file())


if __name__ == "__main__":
    unittest.main()

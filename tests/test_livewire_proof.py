"""The proof tool on a small local site: it must replay without the site, and refuse to pass on anything unrecorded."""
from __future__ import annotations

import http.server
import io
import json
import os
import shutil
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from scripts.livewire import prove, triage
from scripts.livewire.proof.journey import judge, look
from scripts.livewire.proof.tape import Tape, TapeMiss

ZIP = b"PK\x03\x04" + b"\0" * 9000
SITE = {
    "/post": ("text/html", b"<html><title>Tool 2</title><body><h1>Tool 2</h1><p>" + b"About this tool. " * 60
              + b"</p><a href='/files/tool-2.zip'>Download tool-2.zip</a></body></html>"),
    "/files/tool-2.zip": ("application/zip", ZIP),
}


class _Site(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        kind, body = SITE.get(self.path, ("text/html", b""))
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_HEAD = do_GET

    def log_message(self, *_: object) -> None:
        return


class ProofTests(unittest.TestCase):
    """One recording, made once, then used with the site gone."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.temp = Path(tempfile.mkdtemp(prefix="mossdl-proof-test-"))
        cls.patches = [mock.patch.object(prove, "CASES", cls.temp), mock.patch.dict(os.environ, {"MOSSDL_PROOF_TAPE_LOCAL": "1"})]
        for patch in cls.patches:
            patch.start()
        site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Site)
        threading.Thread(target=site.serve_forever, daemon=True).start()
        cls.home = f"http://127.0.0.1:{site.server_port}"
        cls.write("tool", [{"explore": f"{cls.home}/post", "expect": {"gate": None, "first": "tool-2\\.zip"}},
                           {"add": "tool-2\\.zip", "expect": {"end": "file"}}])
        out = io.StringIO()
        with redirect_stdout(out):
            cls.recorded = prove.record("tool")
        cls.said = out.getvalue()
        site.shutdown()
        site.server_close()

    @classmethod
    def tearDownClass(cls) -> None:
        for patch in cls.patches:
            patch.stop()
        shutil.rmtree(cls.temp, ignore_errors=True)

    @classmethod
    def write(cls, name: str, steps: list[dict]) -> None:
        (cls.temp / name).mkdir(exist_ok=True)
        (cls.temp / name / "case.json").write_text(json.dumps({"bundle": f"bundle-{name}", "steps": steps}), encoding="utf-8")

    def replay(self, name: str, steps: list[dict]) -> dict:
        self.write(name, steps)
        if not (self.temp / name / "tape").exists():
            shutil.copytree(self.temp / "tool" / "tape", self.temp / name / "tape")
        return prove.check(name)

    def test_page_to_file_replays_with_the_site_gone(self) -> None:
        self.assertTrue(self.recorded, self.said)
        result = prove.check("tool")
        self.assertEqual(result["verdict"], "PASSED", result["lines"])

    def test_wrong_result_fails_and_unrecorded_page_never_passes(self) -> None:
        wrong = self.replay("wrong", [{"explore": f"{self.home}/post", "expect": {"first": "other\\.zip"}}])
        self.assertEqual(wrong["verdict"], "FAILED")
        # No expectation at all, so only the refused request can stop this from passing.
        unknown = self.replay("unknown", [{"add_url": f"{self.home}/files/never-seen.zip"}])
        self.assertEqual(unknown["verdict"], "RE-RECORD")
        self.assertTrue(any("never-seen.zip" in line for line in unknown["lines"]), unknown["lines"])

    def test_fixed_needs_a_current_passing_case(self) -> None:
        logs = self.temp / "logs"
        (logs / "bundles").mkdir(parents=True)
        (logs / "bundles" / "bundle-tool.json").write_text(json.dumps({"note": "x", "epoch_ms": 1}), encoding="utf-8")

        def mark(*extra: str) -> int:
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()), \
                    mock.patch.object(triage.dev_logs, "resolve_logs_dir", return_value=logs), \
                    mock.patch.dict("sys.modules", {"livewire.prove": prove}):
                return triage.main(["set", "bundle-tool", "fixed", *extra])

        self.assertEqual(mark(), 1)
        prove._save_result("tool", verdict="PASSED", engine="an older engine")
        self.assertEqual(mark(), 1)
        prove._save_result("tool", verdict="PASSED", engine=prove._engine_state())
        self.assertEqual(mark(), 1)
        prove._save_result("tool", before={"verdict": "CAUGHT"})
        self.assertEqual(mark(), 0)
        (self.temp / "tool" / "result.json").unlink()
        self.assertEqual(mark("--unproven", "layout only"), 0)


class ReferrerTests(unittest.TestCase):
    """A site can answer the same address differently depending on the page that is named."""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.runs = 0

    def play(self, key: str, referer: str | None) -> object:
        return Tape(Path(self.temp.name), "replay", self.cursor).play(key, referer)

    def record(self, *answers: tuple[str, str | None]) -> str:
        self.runs += 1
        self.cursor = Path(self.temp.name) / f"cursor{self.runs}"
        tape, key = Tape(Path(self.temp.name), "record", self.cursor), Tape.key("urllib", "GET", f"https://host.test/{self.runs}")
        for value, referer in answers:
            tape.save(key, value, referer=referer)
        return key

    def test_another_referrer_is_a_miss(self) -> None:
        key = self.record(("the file", "https://games.test/"), ("refused", ""))
        self.assertEqual(self.play(key, "https://games.test/"), "the file")
        self.assertEqual(self.play(key, ""), "refused")
        with self.assertRaises(TapeMiss):
            self.play(key, "https://other.test/")
        notes = "".join(file.read_text(encoding="utf-8") for file in self.cursor.glob("notes-*.jsonl"))
        self.assertIn("with referrer https://other.test/", notes)

    def test_old_recordings_still_answer_in_order(self) -> None:
        key = self.record(("first", None), ("second", None))
        self.assertEqual([self.play(key, "https://games.test/"), self.play(key, "")], ["first", "second"])


class JudgeTests(unittest.TestCase):
    def test_file_checks(self) -> None:
        self.assertEqual(look(ZIP, "a.zip"), ("zip", ""))
        self.assertIn("web page", look(b"\n<!DOCTYPE html><html>", "a.zip")[1])
        self.assertIn("not a .mp3", look(ZIP, "a.mp3")[1])
        self.assertEqual(look(ZIP, "a.tar"), ("zip", ""))
        self.assertEqual(look(b"\0" * 257 + b"ustar" + b"\0" * 9, "a.tar"), ("tar", ""))

    def test_unusable_file_fails_the_step(self) -> None:
        self.assertTrue(judge({"end": "file"}, {"end": "file", "file": {"ok": False, "problem": "it is empty"}}))


if __name__ == "__main__":
    unittest.main()

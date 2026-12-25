import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from benchmark.explore_corpus import ranking_gate as gate


def _write(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


class RankingGateTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.out, hard = root / "gate", root / "hard"
        for name, value in (("OUT", self.out), ("HARD", hard), ("FRESH", root / "fresh"), ("RECORDED", ("f",))):
            patcher = mock.patch.object(gate, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        sites = ("a.test", "b.test", "c.test")
        _write(hard / "split5.json", {"test": []})
        _write(hard / "ai_train_notice.json", {})
        _write(hard / "f" / "answers.json", {site: {"right": "old"} for site in sites})
        for site in sites:
            _write(hard / "f" / f"{site}.json", {})

    def test_without_fixes_every_case_is_scored_as_recorded(self):
        cases, corrected, dropped = gate.load_cases()
        self.assertEqual(([c["right"] for c in cases], corrected, dropped), (["old"] * 3, 0, 0))

    def test_fixes_drop_and_correct_cases(self):
        _write(self.out / "answer_fixes.json", {
            "recorded/f/a.test": {"action": "drop"},
            "recorded/f/b.test": {"action": "platform+right", "platform": "linux", "right": "new"},
        })
        cases, corrected, dropped = gate.load_cases()
        self.assertEqual((corrected, dropped), (1, 1))
        by_id = {c["id"]: c for c in cases}
        self.assertEqual(set(by_id), {"recorded/f/b.test", "recorded/f/c.test"})
        self.assertEqual(by_id["recorded/f/b.test"]["right"], "new")
        self.assertEqual(gate.device_of(by_id["recorded/f/b.test"]), ("linux", "x86_64"))
        self.assertEqual(gate.device_of(by_id["recorded/f/c.test"]), ("windows", "x86_64"))

    def test_devices(self):
        self.assertEqual(gate.device_of({"mac": True}), ("macos", "aarch64"))
        self.assertEqual(gate.device_of({"platform": "mac-intel"}), ("macos", "x86_64"))
        self.assertEqual(gate.device_of({"platform": "arm64"}), ("windows", "aarch64"))

    def test_missing_systems_module_is_skipped(self):
        with mock.patch.object(gate.importlib.util, "find_spec", return_value=None), \
                mock.patch.object(gate.importlib, "import_module") as load:
            gate._pretend("linux", "x86_64")
        load.assert_not_called()

    def test_systems_module_is_told_the_case_computer(self):
        module = mock.Mock()
        with mock.patch.object(gate.importlib.util, "find_spec", return_value=object()), \
                mock.patch.object(gate.importlib, "import_module", return_value=module):
            gate._pretend("linux", "x86_64")
        self.assertEqual(module.this_computer(), ("linux", "x86_64"))

    def test_saved_run_round_trip(self):
        path = self.out / "baseline.json"
        gate.write_saved(path, {"x": 1})
        self.assertEqual(gate.read_saved(path), {"x": 1})

    def test_old_baseline_is_refused_with_a_message(self):
        path = self.out / "baseline.json"
        _write(path, {"recorded/f/a.test": {"first": True}})
        with self.assertRaisesRegex(SystemExit, "older ranking gate.*Run `save` again"):
            gate.read_saved(path)

    def test_baseline_from_other_answers_is_refused(self):
        path = self.out / "baseline.json"
        gate.write_saved(path, {})
        _write(self.out / "answer_fixes.json", {})
        with self.assertRaisesRegex(SystemExit, "different answer_fixes.json"):
            gate.read_saved(path)


if __name__ == "__main__":
    unittest.main()

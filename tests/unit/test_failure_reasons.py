"""Failed downloads carry a reason the interface has words for."""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from engine.failure_reasons import _rules, failure_reason
from engine.models import DownloadTask
from engine.route_http import RouteUnavailable
from engine.service import EngineService

ROOT = Path(__file__).resolve().parents[2]


class FailureReasonTests(unittest.TestCase):
    def test_shared_cases(self) -> None:
        # The Rust control plane runs the same file.
        for error, code in json.loads((ROOT / "tests/fixtures/failure_reasons.json").read_text(encoding="utf-8")):
            with self.subTest(error=error):
                self.assertEqual(failure_reason(error), code)

    def test_error_type_and_status(self) -> None:
        self.assertEqual(failure_reason(RouteUnavailable("anything")), "route")
        self.assertEqual(failure_reason("the server said no", 401), "login")

    def test_every_code_has_wording(self) -> None:
        codes = {rule["code"] for rule in _rules()}
        wording = json.loads((ROOT / "src/i18n/locales/en.json").read_text(encoding="utf-8"))["errors"]["failure"]
        self.assertEqual(set(wording), codes)
        source = (ROOT / "src/lib/failureReason.ts").read_text(encoding="utf-8")
        self.assertEqual(set(re.findall(r'"([a-z]+)"', source.split("EXPLAINED = [")[1].split("] as const")[0])), codes)

    def test_reason_is_saved_with_the_task(self) -> None:
        with TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            service = EngineService(Path(folder) / "data")
            try:
                task = DownloadTask("https://example.com/a.bin", folder, state="resolving")
                service.store.save(task)
                service._transition(task, "failed", "TaskFailed", "HTTP 404")
                self.assertEqual(service.store.get(task.id).stage_detail["failure_code"], "removed")
            finally:
                service.close()


if __name__ == "__main__":
    unittest.main()

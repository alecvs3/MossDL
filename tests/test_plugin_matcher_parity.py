"""Python and Rust plugin matchers must not disagree in a way that reaches users.

``tests/fixtures/plugin_matcher_cases.json`` is shared with the Rust test
``matches_shared_python_parity_cases`` in ``plugin_matcher.rs``. This file holds
the fixture to Python's live behaviour; that test holds Rust to the fixture.
``python`` is what ``provider_for`` returns ("none" when it raises). ``rust`` is
present only where Rust is meant to answer differently, with ``why``.

Run the Rust half with:
    cargo test -j 4 -p mossdl-control-plane --lib plugin_matcher
"""

from __future__ import annotations

import fnmatch
import json
import os
import sys
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.errors import EngineError  # noqa: E402
from engine.plugins import PluginRegistry  # noqa: E402

CASES = json.loads((ROOT / "tests" / "fixtures" / "plugin_matcher_cases.json").read_text(encoding="utf-8"))
NOT_A_PLUGIN = {"generic", "none"}


def _hostname(url: str) -> str:
    try:
        return urllib.parse.urlsplit(url).hostname or ""
    except ValueError:
        return ""


class PluginMatcherParityTests(unittest.TestCase):
    registry: PluginRegistry

    @classmethod
    def setUpClass(cls) -> None:
        with mock.patch.dict(os.environ):
            os.environ.pop("TRANSFER_PLUGIN_DIRS", None)
            cls.registry = PluginRegistry()
        cls.addClassCleanup(cls.registry.close)

    def _provider(self, url: str) -> str:
        try:
            return self.registry.provider_for(url)
        except (EngineError, ValueError):
            return "none"

    def test_fixture_matches_python(self) -> None:
        differences = [
            f"{case['url']!r}: fixture={case['python']} python={actual}"
            for case in CASES
            if (actual := self._provider(case["url"])) != case["python"]
        ]
        self.assertFalse(differences, f"{len(differences)} of {len(CASES)} differ:\n" + "\n".join(differences))

    def test_rust_deviations_never_take_a_url_from_a_plugin(self) -> None:
        unsafe = [
            case for case in CASES
            if "rust" in case and (
                not case.get("why")
                or case["rust"] == "generic"
                or (case["python"] not in NOT_A_PLUGIN and case["rust"] != "defer")
            )
        ]
        self.assertEqual(unsafe, [])

    def test_every_plugin_has_an_accepted_url_on_each_host(self) -> None:
        """A new plugin or host needs cases before the two matchers are trusted."""
        missing = [
            f"{plugin_id}: {pattern}"
            for plugin_id, manifest in self.registry.manifests.items()
            if manifest["hosts"] != ["*"]
            for pattern in manifest["hosts"]
            if not any(
                case.get("rust", case["python"]) == plugin_id
                and fnmatch.fnmatch(_hostname(case["url"]), pattern)
                for case in CASES
            )
        ]
        self.assertEqual(missing, [])

    def test_live_plugin_state_only_moves_urls_to_generic(self) -> None:
        """Rust cannot see disabled or quarantined plugins, so this must stay true."""
        disabled = {
            plugin_id: {**health, "enabled": plugin_id in NOT_A_PLUGIN}
            for plugin_id, health in self.registry.health.items()
        }
        with mock.patch.dict(self.registry.health, disabled):
            gained = [
                case["url"] for case in CASES
                if (actual := self._provider(case["url"])) != case["python"] and actual not in NOT_A_PLUGIN
            ]
        self.assertEqual(gained, [])


if __name__ == "__main__":
    unittest.main()

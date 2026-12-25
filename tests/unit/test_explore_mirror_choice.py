"""The star prefers a host whose free downloads have no quota, then the one that asks for the least."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from engine import explore_mirror_choice as choice
from engine.concurrency_auditor import CooldownStatus
from engine.plugin_catalog import ManifestError, load_manifest, validate_manifest


def plugin(quota: str = "", asks: list[str] | None = None, call_seconds: int = 0) -> dict:
    terms = {"quota": quota, **({} if asks is None else {"asks": asks})}
    return {"limits": {"call_seconds": call_seconds}, **({"free_download": terms} if quota else {})}


HOSTS = {
    "free.example": plugin("none", ["wait"]), "slower.example": plugin("slows", []), "silent.example": plugin("unknown", []),
    "undescribed.example": plugin(), "checked.example": plugin("unknown", ["captcha"]), "daily.example": plugin("limited", []),
    "daily-checked.example": plugin("limited", ["captcha"]), "daily-slow.example": plugin("limited", ["captcha"], 260),
}


class MirrorChoiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.busy: set[str] = set()
        for target in (patch.object(choice, "_plugins", return_value=HOSTS),
                       patch.object(choice.host_control, "cooldown", side_effect=lambda host: CooldownStatus(host in self.busy, 60.0, ""))):
            target.start()
            self.addCleanup(target.stop)

    def order(self, *hosts: str) -> list[str]:
        return [host.removesuffix(".example") for host in sorted(hosts, key=choice.effort)]

    def test_no_quota_first_then_unknown_then_limited(self) -> None:
        self.assertEqual(self.order(*reversed([*HOSTS, "stranger.example"])),
                         ["free", "slower", "silent", "undescribed", "checked", "daily", "daily-checked", "daily-slow", "stranger"])

    def test_a_host_that_told_us_to_wait_goes_behind_the_others(self) -> None:
        self.busy = {"free.example"}
        self.assertEqual(self.order("free.example", "daily.example"), ["daily", "free"])

    def test_rows_of_different_files_are_not_compared_on_having_a_plugin(self) -> None:
        self.assertEqual(choice.host_trouble("stranger.example"), choice.host_trouble("undescribed.example"))
        self.assertLess(choice.host_trouble("free.example"), choice.host_trouble("stranger.example"))
        self.assertLess(choice.host_trouble("stranger.example"), choice.host_trouble("daily.example"))

    def test_rust_is_given_the_same_order(self) -> None:
        self.busy = {"slower.example"}
        given = choice.host_quality([*HOSTS, "www.free.example", "stranger.example", ""])
        self.assertEqual(set(given), set(HOSTS) - {"undescribed.example"})
        self.assertEqual(sorted(given, key=given.get, reverse=True), sorted(given, key=choice.host_trouble))
        self.assertEqual(choice.host_quality(["daily.example", "stranger.example"]), {}, "one host has no rival")
        self.assertTrue(all(-2 <= value <= 2 for value in given.values()))

    def test_terms_of_a_host_and_its_subdomain(self) -> None:
        self.assertEqual(choice.host_terms("www.free.example"), {"quota": "none", "asks": ["wait"]})
        self.assertEqual(choice.host_terms("silent.example"), {"quota": "unknown", "asks": []})
        self.assertEqual(choice.host_terms("undescribed.example"), None)
        self.assertEqual(choice.host_terms("stranger.example"), None)
        self.assertEqual(choice.host_terms("notfree.example"), None)


class FreeDownloadFieldTests(unittest.TestCase):
    def test_a_known_quota_names_its_source(self) -> None:
        from pathlib import Path
        manifest = load_manifest(Path(choice.__file__).resolve().parents[1] / "plugins" / "generic")
        for terms, ok in (({"quota": "unknown"}, True), ({"quota": "none", "asks": [], "source": "https://host.example/faq"}, True),
                          ({"quota": "none"}, False), ({"quota": "plenty"}, False), ({"quota": "unknown", "asks": ["money"]}, False),
                          ({"quota": "unknown", "speed": 1}, False), ("none", False)):
            with self.subTest(terms):
                if ok:
                    validate_manifest({**manifest, "free_download": terms})
                else:
                    self.assertRaises(ManifestError, validate_manifest, {**manifest, "free_download": terms})

    def test_every_file_host_says_what_is_known(self) -> None:
        choice._plugins.cache_clear()
        missing = {m["id"] for m in choice._plugins().values() if m.get("category") in ("file-host", "cloud") and "free_download" not in m}
        self.assertEqual(missing, set())


if __name__ == "__main__":
    unittest.main()

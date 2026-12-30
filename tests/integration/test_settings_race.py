"""Settings changed at the same moment must all stay."""
from __future__ import annotations

import tempfile
import threading
import unittest

from engine.service import EngineService

CHANGES = [
    ("appearance", "colorMode", "light"), ("appearance", "themeName", "daylight"),
    ("network", "connectionsPerFile", 4), ("network", "timeoutSeconds", 60),
    ("general", "retryCount", 5), ("media", "mediaMaxResolution", "480"),
]


class SettingsRaceTests(unittest.TestCase):
    def test_no_change_is_undone_by_another(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            service = EngineService(folder)
            self.addCleanup(service.close)
            start = threading.Barrier(len(CHANGES))
            errors: list[Exception] = []

            def save(section: str, key: str, value: object) -> None:
                start.wait()
                try:
                    service.dispatch("ui_settings_update", {"settings": {section: {key: value}}})
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=save, args=change) for change in CHANGES]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(errors, [])
            settings = service.dispatch("ui_settings_get", {})
            for section, key, value in CHANGES:
                self.assertEqual(settings[section][key], value, f"{section}.{key} was undone by another change")


if __name__ == "__main__":
    unittest.main()

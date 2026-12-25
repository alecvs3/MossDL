"""Unit tests for Step 4: dead-link FileDetails caching (404/410) and private Google Drive NeedsUser auth_required."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from engine.errors import NeedsUser, ProviderMappedError
from engine.file_details import FileDetails, name_and_size
from engine.providers.hosted import GoogleDriveProvider


class _StubPlugins:
    def __init__(self, exc: Exception) -> None:
        self._exc = exc

    def provider_for(self, _url: str) -> str:
        return "sharepoint"

    def can_describe(self, _provider: str) -> bool:
        return True

    def describe(self, _url: str) -> list:
        raise self._exc


class Step4DeadLinksAndDriveTests(unittest.TestCase):
    def test_file_details_caches_404_as_dead_and_name_and_size_ignores_dead(self) -> None:
        err = ProviderMappedError("File not found", "not_found", status_code=404)
        plugins = _StubPlugins(err)
        fd = FileDetails(plugins)
        try:
            details = fd.ask("https://share.test/gone").result(timeout=5)
            self.assertIsNotNone(details)
            self.assertTrue(details["dead"])
            self.assertEqual(details["status"], 404)
            fresh, cached = fd.known("https://share.test/gone")
            self.assertTrue(fresh)
            self.assertTrue(cached["dead"])
            # name_and_size must still return ("", None) for dead entries
            plugins._file_details = fd
            self.assertEqual(name_and_size(plugins, "https://share.test/gone"), ("", None))
        finally:
            fd.close()

    def test_private_google_drive_folder_raises_needs_user_auth_required(self) -> None:
        with patch("engine.providers.hosted._fetch", return_value=(b"<html><body>Sign in</body></html>", "https://drive.google.com/drive/folders/abc123456789", {})):
            with self.assertRaises(NeedsUser) as ctx:
                GoogleDriveProvider.enumerate("https://drive.google.com/drive/folders/abc123456789")
        self.assertEqual(ctx.exception.action, "auth_required")
        self.assertIn("public listing or API key", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()

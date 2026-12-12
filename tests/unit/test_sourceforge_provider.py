"""Unit tests for SourceForgeProvider direct mirror resolution."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from engine.errors import ProviderMappedError, ProviderUnavailable
from engine.providers.mod_lockers import SourceForgeProvider


class _FakeResp:
    def __init__(self, status: int, url: str, headers: dict[str, str], payload: bytes) -> None:
        self.status = status
        self._url = url
        self.headers = headers
        self._payload = payload

    def geturl(self) -> str:
        return self._url

    def read(self, n: int = -1) -> bytes:
        return self._payload[:n] if n >= 0 else self._payload

    def __enter__(self) -> _FakeResp:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


class TestSourceForgeProvider(unittest.TestCase):
    def test_to_direct_mirror_url_parses_project_download(self) -> None:
        target, fallback = SourceForgeProvider._to_direct_mirror_url(
            "https://sourceforge.net/projects/openofficeorg.mirror/files/4.1.17/binaries/en-US/Apache_OpenOffice_4.1.17_Win_x86_install_en-US.exe/download"
        )
        self.assertEqual(
            target,
            "https://downloads.sourceforge.net/project/openofficeorg.mirror/4.1.17/binaries/en-US/Apache_OpenOffice_4.1.17_Win_x86_install_en-US.exe",
        )
        self.assertEqual(fallback, "Apache_OpenOffice_4.1.17_Win_x86_install_en-US.exe")

    def test_resolve_returns_verified_binary_item(self) -> None:
        mirror_url = (
            "https://cytranet.dl.sourceforge.net/project/openofficeorg.mirror/4.1.17/binaries/en-US/"
            "Apache_OpenOffice_4.1.17_Win_x86_install_en-US.exe?viasf=1"
        )
        fake = _FakeResp(
            206,
            mirror_url,
            {
                "Content-Type": "application/octet-stream",
                "Content-Range": "bytes 0-511/143243640",
            },
            b"MZ\x90\x00" + b"\x00" * 60,
        )
        with patch("engine.providers.mod_lockers.http_client.request", return_value=fake) as req:
            items = SourceForgeProvider.resolve(
                "https://sourceforge.net/projects/openofficeorg.mirror/files/4.1.17/binaries/en-US/"
                "Apache_OpenOffice_4.1.17_Win_x86_install_en-US.exe/download"
            )
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item.provider, "sourceforge")
        self.assertEqual(item.display_name, "Apache_OpenOffice_4.1.17_Win_x86_install_en-US.exe")
        self.assertEqual(item.size, 143243640)
        self.assertEqual(item.direct_url, mirror_url)
        self.assertEqual(item.headers.get("User-Agent"), "curl/8.7.1")
        self.assertNotIn("Referer", req.call_args.kwargs.get("headers", {}))

    def test_resolve_rejects_html_and_maps_404(self) -> None:
        html_resp = _FakeResp(200, "https://sourceforge.net/", {"Content-Type": "text/html"}, b"<!DOCTYPE html>")
        with patch("engine.providers.mod_lockers.http_client.request", return_value=html_resp):
            with self.assertRaises(ProviderUnavailable):
                SourceForgeProvider.resolve("https://sourceforge.net/projects/foo/files/bar.zip/download")

        nf_resp = _FakeResp(404, "https://downloads.sourceforge.net/project/foo/missing.zip", {}, b"not found")
        with patch("engine.providers.mod_lockers.http_client.request", return_value=nf_resp):
            with self.assertRaises(ProviderMappedError) as ctx:
                SourceForgeProvider.resolve("https://sourceforge.net/projects/foo/files/missing.zip/download")
        self.assertEqual(ctx.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()

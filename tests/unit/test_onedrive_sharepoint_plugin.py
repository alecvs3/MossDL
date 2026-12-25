"""Offline unit tests for the unified OneDrive & SharePoint plugin."""

from __future__ import annotations

import io
import json
import pathlib
import unittest
import urllib.error
from unittest import mock

from engine.errors import NeedsUser, ProviderMappedError
from engine.plugin_catalog import load_manifest
from engine.plugins import _matches_manifest
from plugins.onedrive import hooks
from plugins.onedrive.http_session import Session, map_http_error
from plugins.onedrive.provider import OneDriveSharePointProvider, _encode_share_token


class _FakeSession(Session):
    """Deterministic in-memory HTTP session for offline unit tests."""

    def __init__(self, responses: dict[str, object], cookies: dict[str, str] | None = None) -> None:
        super().__init__(secrets=None)
        self._responses = responses
        self._fake_cookies = dict(cookies or {})
        self.calls: list[tuple[str, str]] = []

    def cookies_dict(self) -> dict[str, str]:
        return dict(self._fake_cookies)

    def request(self, url: str, *, method: str = "GET", headers=None, data=None, context: str = "OneDrive/SharePoint"):
        self.calls.append((method, url))
        handler = self._responses.get(url)
        if handler is None:
            for key, value in self._responses.items():
                if key.endswith("*") and url.startswith(key[:-1]):
                    handler = value
                    break
        if handler is None:
            raise AssertionError(f"Unexpected HTTP {method} {url}")
        if isinstance(handler, Exception):
            if isinstance(handler, urllib.error.HTTPError):
                raise map_http_error(handler, context) from handler
            raise handler
        if callable(handler):
            return handler(url, method, headers, data)
        final_url, resp_headers, body = handler
        if isinstance(body, dict):
            body = json.dumps(body).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        return final_url, resp_headers, body


def _http_error(url: str, code: int, headers: dict[str, str] | None = None) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, f"HTTP {code}", hdrs=headers or {}, fp=None)


class OneDriveSharePointPluginTests(unittest.TestCase):
    def test_manifest_validation_and_host_matching(self) -> None:
        plugin_dir = pathlib.Path(__file__).resolve().parents[2] / "plugins" / "onedrive"
        manifest = load_manifest(plugin_dir)
        self.assertTrue(manifest["capabilities"]["folders"])
        self.assertEqual(set(manifest["hooks"].keys()), {"describe", "enumerate", "resolve", "refresh"})
        for url in (
            "https://1drv.ms/u/s!AbCdEf",
            "https://onedrive.live.com/?id=123&cid=456",
            "https://contoso.sharepoint.com/:f:/g/personal/alice/Token",
            "https://contoso-my.sharepoint-df.com/:u:/g/personal/bob/Token",
        ):
            self.assertTrue(_matches_manifest(manifest, url), f"Expected match for {url}")
        self.assertFalse(_matches_manifest(manifest, "https://example.com/file.zip"))

    def test_1drv_ms_single_file_resolution(self) -> None:
        short_url = "https://1drv.ms/u/s!AkTestToken"
        canonical = "https://onedrive.live.com/redir?resid=123!456&authkey=!abc"
        token = _encode_share_token(canonical)
        api_url = f"https://api.onedrive.com/v1.0/shares/{token}/driveItem?$expand=children"
        fake = _FakeSession({
            short_url: (canonical, {}, b""),
            api_url: (
                api_url,
                {},
                {
                    "id": "123!456",
                    "name": "archive.zip",
                    "size": 1048576,
                    "file": {"mimeType": "application/zip"},
                    "@microsoft.graph.downloadUrl": "https://public.dm.files.1drv.com/y4mTest/archive.zip",
                },
            ),
        })
        with mock.patch("plugins.onedrive.provider.Session", return_value=fake):
            items = OneDriveSharePointProvider.resolve(short_url)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].display_name, "archive.zip")
        self.assertEqual(items[0].size, 1048576)
        self.assertEqual(items[0].direct_url, "https://public.dm.files.1drv.com/y4mTest/archive.zip")
        self.assertEqual(items[0].metadata["type"], "file")

    def test_onedrive_nested_folder_tree_and_pagination(self) -> None:
        folder_url = "https://onedrive.live.com/?id=ROOT!1&cid=ABC"
        token = _encode_share_token(folder_url)
        root_api = f"https://api.onedrive.com/v1.0/shares/{token}/driveItem?$expand=children"
        root_page2 = f"https://api.onedrive.com/v1.0/shares/{token}/driveItem/children?$skiptoken=p2"
        sub_api = f"https://api.onedrive.com/v1.0/shares/{token}/items/SUB%212/children"
        fake = _FakeSession({
            root_api: (
                root_api,
                {},
                {
                    "id": "ROOT!1",
                    "name": "Photos",
                    "folder": {"childCount": 3},
                    "children": [
                        {
                            "id": "FILE!1",
                            "name": "cover.jpg",
                            "size": 2048,
                            "file": {},
                            "@microsoft.graph.downloadUrl": "https://files.1drv.com/cover.jpg",
                        },
                        {"id": "SUB!2", "name": "Trip", "folder": {"childCount": 1}},
                    ],
                    "children@odata.nextLink": root_page2,
                },
            ),
            sub_api: (
                sub_api,
                {},
                {
                    "value": [
                        {
                            "id": "FILE!2",
                            "name": "beach.png",
                            "size": 4096,
                            "file": {},
                            "@microsoft.graph.downloadUrl": "https://files.1drv.com/beach.png",
                        }
                    ]
                },
            ),
            root_page2: (
                root_page2,
                {},
                {
                    "value": [
                        {
                            "id": "FILE!3",
                            "name": "notes.txt",
                            "size": 128,
                            "file": {},
                            "@microsoft.graph.downloadUrl": "https://files.1drv.com/notes.txt",
                        }
                    ]
                },
            ),
        })
        with mock.patch("plugins.onedrive.provider.Session", return_value=fake):
            tree = OneDriveSharePointProvider.enumerate(folder_url)
            files_only = OneDriveSharePointProvider.resolve(folder_url)

        self.assertEqual([(i.metadata["type"], i.relative_path) for i in tree], [
            ("folder", "Photos"),
            ("file", "Photos/cover.jpg"),
            ("folder", "Photos/Trip"),
            ("file", "Photos/Trip/beach.png"),
            ("file", "Photos/notes.txt"),
        ])
        self.assertEqual([i.relative_path for i in files_only], [
            "Photos/cover.jpg",
            "Photos/Trip/beach.png",
            "Photos/notes.txt",
        ])
        self.assertEqual(tree[3].parent_id, "SUB!2")
        self.assertEqual(tree[3].size, 4096)

    def test_onedrive_direct_url_fallback_on_400(self) -> None:
        url = "https://onedrive.live.com/download?resid=123!999&file=report.pdf"
        token = _encode_share_token(url)
        api_url = f"https://api.onedrive.com/v1.0/shares/{token}/driveItem?$expand=children"
        fake = _FakeSession({api_url: _http_error(api_url, 400)})
        with mock.patch("plugins.onedrive.provider.Session", return_value=fake):
            items = OneDriveSharePointProvider.resolve(url)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].display_name, "report.pdf")
        self.assertIn("download=1", items[0].direct_url or "")

    def test_sharepoint_folder_tree_via_render_list_data_as_stream(self) -> None:
        share_url = "https://contoso.sharepoint.com/:f:/g/sites/Docs/EgShareToken?e=abc"
        redirected = (
            "https://contoso.sharepoint.com/sites/Docs/Shared%20Documents/Forms/AllItems.aspx"
            "?id=%2Fsites%2FDocs%2FShared%20Documents%2FReleases"
        )
        root_ep = (
            "https://contoso.sharepoint.com/sites/Docs/_api/web/"
            "GetListUsingPath(DecodedUrl=@a1)/RenderListDataAsStream"
            "?@a1='%2Fsites%2FDocs%2FShared%20Documents'"
            "&RootFolder=%2Fsites%2FDocs%2FShared%20Documents%2FReleases&TryNewExperienceSingle=TRUE"
        )
        sub_ep = (
            "https://contoso.sharepoint.com/sites/Docs/_api/web/"
            "GetListUsingPath(DecodedUrl=@a1)/RenderListDataAsStream"
            "?@a1='%2Fsites%2FDocs%2FShared%20Documents'"
            "&RootFolder=%2Fsites%2FDocs%2FShared%20Documents%2FReleases%2Fv1&TryNewExperienceSingle=TRUE"
        )
        fake = _FakeSession(
            {
                share_url: (redirected, {}, b"<html></html>"),
                root_ep: (
                    root_ep,
                    {},
                    {
                        "ListData": {
                            "Row": [
                                {
                                    "FSObjType": "0",
                                    "FileLeafRef": "README.md",
                                    "FileRef": "/sites/Docs/Shared Documents/Releases/README.md",
                                    "File_x0020_Size": "512",
                                    "UniqueId": "{1111-2222}",
                                },
                                {
                                    "FSObjType": "1",
                                    "FileLeafRef": "v1",
                                    "FileRef": "/sites/Docs/Shared Documents/Releases/v1",
                                },
                            ]
                        }
                    },
                ),
                sub_ep: (
                    sub_ep,
                    {},
                    {
                        "ListData": {
                            "Row": [
                                {
                                    "FSObjType": "0",
                                    "FileLeafRef": "app.msi",
                                    "FileRef": "/sites/Docs/Shared Documents/Releases/v1/app.msi",
                                    "File_x0020_Size": "99999",
                                    "UniqueId": "{3333-4444}",
                                }
                            ]
                        }
                    },
                ),
            },
            cookies={"FedAuth": "tok123", "rtFa": "rt456"},
        )
        with mock.patch("plugins.onedrive.provider.Session", return_value=fake):
            tree = OneDriveSharePointProvider.enumerate(share_url)
            files = OneDriveSharePointProvider.resolve(share_url)

        self.assertEqual([(i.metadata["type"], i.relative_path) for i in tree], [
            ("folder", "Releases"),
            ("file", "Releases/README.md"),
            ("folder", "Releases/v1"),
            ("file", "Releases/v1/app.msi"),
        ])
        self.assertEqual(len(files), 2)
        self.assertEqual(files[1].size, 99999)
        self.assertEqual(files[1].cookies, {"FedAuth": "tok123", "rtFa": "rt456"})
        self.assertIn("/sites/Docs/_layouts/15/download.aspx?SourceUrl=", files[1].direct_url or "")

    def test_sharepoint_single_file_resolution_and_hooks(self) -> None:
        share_url = "https://contoso.sharepoint.com/:u:/g/personal/alice/EzFileToken?e=xyz"
        redirected = (
            "https://contoso.sharepoint.com/personal/alice/_layouts/15/onedrive.aspx"
            "?id=%2Fpersonal%2Falice%2FDocuments%2Fdeck.pptx&UniqueId=%7BAAAA-BBBB%7D"
        )
        fake = _FakeSession(
            {share_url: (redirected, {}, b"")},
            cookies={"FedAuth": "anon-cookie"},
        )
        with mock.patch("plugins.onedrive.provider.Session", return_value=fake):
            resolved = hooks.resolve({"url": share_url})
            refreshed = hooks.refresh({"item": {"source_url": share_url}})
        self.assertEqual(len(resolved), 1)
        self.assertEqual(resolved[0]["display_name"], "deck.pptx")
        self.assertEqual(
            resolved[0]["direct_url"],
            "https://contoso.sharepoint.com/personal/alice/_layouts/15/download.aspx?UniqueId=AAAA-BBBB",
        )
        self.assertEqual(resolved[0]["cookies"], {"FedAuth": "anon-cookie"})
        self.assertEqual(refreshed[0]["direct_url"], resolved[0]["direct_url"])

    def test_error_mapping_401_403_404_429_and_login_redirect(self) -> None:
        sp_url = "https://contoso.sharepoint.com/:f:/g/sites/Private/Token"
        for code, expected_cat in ((401, "auth_required"), (403, "auth_required"), (404, "not_found"), (429, "quota")):
            fake = _FakeSession({sp_url: _http_error(sp_url, code, {"Retry-After": "12"} if code == 429 else {})})
            with mock.patch("plugins.onedrive.provider.Session", return_value=fake):
                with self.assertRaises(ProviderMappedError) as ctx:
                    OneDriveSharePointProvider.enumerate(sp_url)
            self.assertEqual(ctx.exception.category, expected_cat)
            self.assertEqual(ctx.exception.status_code, code)

        # Auth redirect to login.microsoftonline.com
        fake_login = _FakeSession({
            sp_url: ("https://login.microsoftonline.com/common/oauth2/authorize?client_id=1", {}, b"")
        })
        with mock.patch("plugins.onedrive.provider.Session", return_value=fake_login):
            with self.assertRaises(ProviderMappedError) as ctx:
                OneDriveSharePointProvider.enumerate(sp_url)
        self.assertEqual(ctx.exception.category, "auth_required")
        self.assertEqual(ctx.exception.status_code, 401)

        with self.assertRaises(NeedsUser):
            OneDriveSharePointProvider.enumerate("")


if __name__ == "__main__":
    unittest.main()

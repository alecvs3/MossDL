from __future__ import annotations

import base64
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch
import urllib.error

from engine.errors import NeedsUser, ProviderMappedError, ProviderUnavailable

ROOT = Path(__file__).resolve().parents[2]
SWISS_DIR = ROOT / "plugins" / "swisstransfer"
FILEMAIL_DIR = ROOT / "plugins" / "filemail"


def _load_hooks(plugin_dir: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, plugin_dir / "hooks.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _FakeResponse:
    def __init__(self, body: str | dict, status: int = 200, url: str = "") -> None:
        self._raw = (json.dumps(body) if isinstance(body, dict) else body).encode("utf-8")
        self.status = status
        self._url = url

    def read(self, _limit: int = -1) -> bytes:
        return self._raw

    def geturl(self) -> str:
        return self._url

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *_args) -> None:
        return None


def _http_error(url: str, code: int, body: str | dict) -> urllib.error.HTTPError:
    raw = (json.dumps(body) if isinstance(body, dict) else body).encode("utf-8")
    return urllib.error.HTTPError(url, code, f"HTTP {code}", {}, io.BytesIO(raw))


class ManifestTests(unittest.TestCase):
    def test_manifests_are_valid_schema_v2(self) -> None:
        for plugin_dir, expected_id, expected_host in [
            (SWISS_DIR, "swisstransfer", "swisstransfer.com"),
            (FILEMAIL_DIR, "filemail", "filemail.com"),
        ]:
            manifest = json.loads((plugin_dir / "manifest.jsonc").read_text(encoding="utf-8"))
            self.assertEqual(manifest["schema_version"], 2)
            self.assertEqual(manifest["id"], expected_id)
            self.assertIn(expected_host, manifest["hosts"])
            self.assertTrue(manifest["capabilities"]["folders"])
            self.assertTrue(manifest["capabilities"]["passwords"])
            self.assertEqual(set(manifest["hooks"].keys()), {"describe", "enumerate", "resolve", "refresh"})


class SwissTransferPluginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.hooks = _load_hooks(SWISS_DIR, "test_swisstransfer_hooks")

    def test_invalid_url_raises_provider_unavailable(self) -> None:
        with self.assertRaises(ProviderUnavailable):
            self.hooks.resolve({"url": "https://example.com/d/12345678"})
        with self.assertRaises(ProviderUnavailable):
            self.hooks.resolve({"url": "https://www.swisstransfer.com/about"})

    def test_single_file_resolve_and_refresh(self) -> None:
        link_uuid = "8e25d3b7-d334-42f0-a563-57a02d91786b"
        file_uuid = "6ebc5a6e-a329-4aa0-85c4-8af491857cfc"
        payload = {
            "result": "success",
            "data": {
                "linkUUID": link_uuid,
                "downloadHost": "dl-x8tbdpiz.swisstransfer.com",
                "expiredDate": "2027-01-01T00:00:00Z",
                "container": {
                    "UUID": "2a297907-10e1-4663-8d51-8f2a6bb7c539",
                    "files": [{
                        "UUID": file_uuid,
                        "fileName": "photos.zip",
                        "fileSizeInBytes": 525245,
                    }],
                },
            },
        }
        url = f"https://www.swisstransfer.com/d/{link_uuid}"
        with patch.object(self.hooks._PROVIDER.route_http, "urlopen", return_value=_FakeResponse(payload)):
            resolved = self.hooks.resolve({"url": url, "secrets": {}})
            refreshed = self.hooks.refresh({"item": {"source_url": url}, "secrets": {}})
        self.assertEqual(len(resolved), 1)
        self.assertEqual(resolved[0]["display_name"], "photos.zip")
        self.assertEqual(resolved[0]["size"], 525245)
        self.assertEqual(
            resolved[0]["direct_url"],
            f"https://dl-x8tbdpiz.swisstransfer.com/api/download/{link_uuid}/{file_uuid}",
        )
        self.assertEqual(resolved[0]["metadata"]["type"], "file")
        self.assertEqual(refreshed[0]["direct_url"], resolved[0]["direct_url"])

    def test_multi_file_nested_folder_enumerate_and_selection(self) -> None:
        link_uuid = "11111111-2222-3333-4444-555555555555"
        payload = {
            "result": "success",
            "data": {
                "linkUUID": link_uuid,
                "downloadHost": "dl-abc.swisstransfer.com",
                "container": {
                    "name": "ProjectBundle",
                    "files": [
                        {"UUID": "f1", "fileName": "docs/readme.txt", "fileSizeInBytes": 120},
                        {"UUID": "f2", "fileName": "docs/specs/v1.pdf", "fileSizeInBytes": 2048},
                        {"UUID": "f3", "fileName": "cover.png", "fileSizeInBytes": 4096},
                    ],
                },
            },
        }
        url = f"https://swisstransfer.com/d/{link_uuid}"
        with patch.object(self.hooks._PROVIDER.route_http, "urlopen", return_value=_FakeResponse(payload)):
            tree = self.hooks.enumerate({"url": url, "secrets": {}})
            selected = self.hooks.resolve({"url": url, "secrets": {"selected_item_ids": ["f2"]}})

        folders = [n for n in tree if n["metadata"]["type"] == "folder"]
        files = [n for n in tree if n["metadata"]["type"] == "file"]
        self.assertEqual(len(folders), 3)  # root + docs + docs/specs
        self.assertTrue(all(n["metadata"]["mode"] == "tree" and n["direct_url"] is None for n in folders))
        self.assertEqual(len(files), 3)
        self.assertEqual(files[1]["relative_path"], "ProjectBundle/docs/specs/v1.pdf")
        self.assertEqual(files[1]["direct_url"], f"https://dl-abc.swisstransfer.com/api/download/{link_uuid}/f2")
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["item_id"], "f2")

    def test_password_required_and_base64_authorization_header(self) -> None:
        link_uuid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        url = f"https://www.swisstransfer.com/d/{link_uuid}"
        with patch.object(self.hooks._PROVIDER.route_http, "urlopen", side_effect=_http_error(url, 401, "{}")):
            with self.assertRaises(NeedsUser) as ctx:
                self.hooks.resolve({"url": url, "secrets": {}})
        self.assertEqual(ctx.exception.action, "password")

        captured_headers: dict[str, str] = {}

        def _fake_open(req, timeout=20):
            captured_headers.update(dict(req.header_items()))
            return _FakeResponse({
                "data": {
                    "downloadHost": "dl-sec.swisstransfer.com",
                    "container": {"files": [{"UUID": "f9", "fileName": "secret.zip", "fileSizeInBytes": 99}]},
                }
            })

        with patch.object(self.hooks._PROVIDER.route_http, "urlopen", side_effect=_fake_open):
            items = self.hooks.resolve({"url": url, "secrets": {"password": "my-secret"}})
        expected_auth = base64.b64encode(b"my-secret").decode("ascii")
        self.assertEqual(captured_headers.get("Authorization"), expected_auth)
        self.assertEqual(items[0]["headers"].get("Authorization"), expected_auth)

    def test_expired_and_404_mapped_to_not_found(self) -> None:
        url = "https://www.swisstransfer.com/d/00000000-0000-0000-0000-000000000000"
        with patch.object(self.hooks._PROVIDER.route_http, "urlopen", side_effect=_http_error(url, 404, "<html>404</html>")):
            with self.assertRaises(ProviderMappedError) as ctx:
                self.hooks.resolve({"url": url, "secrets": {}})
        self.assertEqual(ctx.exception.category, "not_found")
        self.assertEqual(ctx.exception.status_code, 404)

        with patch.object(self.hooks._PROVIDER.route_http, "urlopen", return_value=_FakeResponse({"type": "expired"})):
            with self.assertRaises(ProviderMappedError) as ctx2:
                self.hooks.enumerate({"url": url, "secrets": {}})
        self.assertEqual(ctx2.exception.category, "not_found")


class FilemailPluginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.hooks = _load_hooks(FILEMAIL_DIR, "test_filemail_hooks")

    def test_invalid_url_raises_provider_unavailable(self) -> None:
        with self.assertRaises(ProviderUnavailable):
            self.hooks.resolve({"url": "https://example.com/d/abc12345"})
        with self.assertRaises(ProviderUnavailable):
            self.hooks.resolve({"url": "https://www.filemail.com/pricing"})

    def test_single_file_resolve_and_fil_email_redirect(self) -> None:
        payload = {
            "responsestatus": "OK",
            "transfer": {
                "id": "gaaihvyksuejqub",
                "files": [{
                    "fileid": "file-1",
                    "filename": "clip.mp4",
                    "filesize": 1048576,
                    "downloadurl": "https://8888.filemail.com/api/file/get?filekey=abc123",
                    "md5": "247797b2eb3e8e4ce398f66dbd9e7879",
                }],
            },
        }
        calls: list[str] = []

        def _fake_open(req, timeout=20):
            calls.append(req.full_url)
            if "fil.email" in req.full_url:
                return _FakeResponse("", 200, url="https://www.filemail.com/d/gaaihvyksuejqub")
            return _FakeResponse(payload)

        with patch.object(self.hooks._PROVIDER.route_http, "urlopen", side_effect=_fake_open):
            items = self.hooks.resolve({"url": "https://fil.email/short99", "secrets": {}})
            refreshed = self.hooks.refresh({"item": {"source_url": "https://app.filemail.com/d/gaaihvyksuejqub"}, "secrets": {}})

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["display_name"], "clip.mp4")
        self.assertEqual(items[0]["size"], 1048576)
        self.assertEqual(items[0]["direct_url"], "https://8888.filemail.com/api/file/get?filekey=abc123")
        self.assertEqual(items[0]["checksum"], "md5:247797b2eb3e8e4ce398f66dbd9e7879")
        self.assertEqual(refreshed[0]["direct_url"], items[0]["direct_url"])

    def test_multi_file_folder_enumeration_and_selection(self) -> None:
        payload = {
            "transfer": {
                "id": "tr123456",
                "subject": "MediaPack",
                "files": [
                    {"fileid": "a", "filename": "raw/img1.jpg", "filesize": 500, "downloadurl": "https://dl.filemail.com/a"},
                    {"fileid": "b", "filename": "raw/img2.jpg", "filesize": 600, "downloadurl": "https://dl.filemail.com/b"},
                    {"fileid": "c", "filename": "notes.txt", "filesize": 42, "downloadurl": "https://dl.filemail.com/c"},
                ],
            }
        }
        url = "https://www.filemail.com/d/tr123456"
        with patch.object(self.hooks._PROVIDER.route_http, "urlopen", return_value=_FakeResponse(payload)):
            tree = self.hooks.enumerate({"url": url, "secrets": {}})
            selected = self.hooks.resolve({"url": url, "secrets": {"selected_item_ids": "a,c"}})

        folders = [n for n in tree if n["metadata"]["type"] == "folder"]
        files = [n for n in tree if n["metadata"]["type"] == "file"]
        self.assertEqual(len(folders), 2)  # root MediaPack + raw
        self.assertTrue(all(n["metadata"]["mode"] == "tree" and n["direct_url"] is None for n in folders))
        self.assertEqual(len(files), 3)
        self.assertEqual(files[0]["relative_path"], "MediaPack/raw/img1.jpg")
        self.assertEqual([s["item_id"] for s in selected], ["a", "c"])

    def test_password_required_and_supplied_password_query_param(self) -> None:
        url = "https://www.filemail.com/d/locked123"
        err = _http_error(url, 401, {"responsestatus": "PasswordRequired", "errormessage": "Password required"})
        with patch.object(self.hooks._PROVIDER.route_http, "urlopen", side_effect=err):
            with self.assertRaises(NeedsUser) as ctx:
                self.hooks.resolve({"url": url, "secrets": {}})
        self.assertEqual(ctx.exception.action, "password")

        seen_urls: list[str] = []

        def _fake_open(req, timeout=20):
            seen_urls.append(req.full_url)
            return _FakeResponse({
                "transfer": {
                    "id": "locked123",
                    "files": [{"fileid": "f1", "filename": "doc.pdf", "filesize": 100, "downloadurl": "https://dl.filemail.com/f1"}],
                }
            })

        with patch.object(self.hooks._PROVIDER.route_http, "urlopen", side_effect=_fake_open):
            items = self.hooks.resolve({"url": url, "secrets": {"password": "s3cr3t"}})
        self.assertIn("password=s3cr3t", seen_urls[0])
        self.assertEqual(items[0]["display_name"], "doc.pdf")

    def test_live_http_500_invalid_parameter_and_expired_mapped_to_404(self) -> None:
        url = "https://www.filemail.com/d/nonexistent123"
        live_like_error = _http_error(url, 500, {
            "responsestatus": "InvalidParameter",
            "errorcode": 1002,
            "errormessage": "Wrong transferid (nonexistent123)",
        })
        with patch.object(self.hooks._PROVIDER.route_http, "urlopen", side_effect=live_like_error):
            with self.assertRaises(ProviderMappedError) as ctx:
                self.hooks.resolve({"url": url, "secrets": {}})
        self.assertEqual(ctx.exception.category, "not_found")
        self.assertEqual(ctx.exception.status_code, 404)

        expired_payload = {"responsestatus": "TransferExpired", "errormessage": "Transfer has expired"}
        with patch.object(self.hooks._PROVIDER.route_http, "urlopen", return_value=_FakeResponse(expired_payload)):
            with self.assertRaises(ProviderMappedError) as ctx2:
                self.hooks.enumerate({"url": url, "secrets": {}})
        self.assertEqual(ctx2.exception.category, "not_found")


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from engine.errors import NeedsUser, ProviderMappedError, ProviderUnavailable


PLUGIN_DIR = Path(__file__).resolve().parents[2] / "plugins" / "terabox"


def _load_plugin():
    sys.path.insert(0, str(PLUGIN_DIR))
    try:
        p_spec = importlib.util.spec_from_file_location("provider", PLUGIN_DIR / "provider.py")
        p_mod = importlib.util.module_from_spec(p_spec)
        assert p_spec and p_spec.loader
        sys.modules["provider"] = p_mod
        p_spec.loader.exec_module(p_mod)

        h_spec = importlib.util.spec_from_file_location("terabox_test_hooks", PLUGIN_DIR / "hooks.py")
        h_mod = importlib.util.module_from_spec(h_spec)
        assert h_spec and h_spec.loader
        h_spec.loader.exec_module(h_mod)
        return p_mod, h_mod
    finally:
        sys.path.pop(0)
        sys.modules.pop("provider", None)


class _FakeResponse:
    def __init__(self, body: str | dict, status: int = 200, headers: dict[str, str] | None = None) -> None:
        raw = json.dumps(body) if isinstance(body, dict) else body
        self._data = raw.encode("utf-8")
        self.status = status
        self.headers = headers or {}

    def read(self, _limit: int = -1) -> bytes:
        return self._data


class TeraBoxPluginTests(unittest.TestCase):
    def setUp(self) -> None:
        self.provider, self.hooks = _load_plugin()

    def test_manifest_schema_v2_and_hosts(self) -> None:
        manifest = json.loads((PLUGIN_DIR / "manifest.jsonc").read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema_version"], 2)
        self.assertEqual(manifest["id"], "terabox")
        self.assertTrue(manifest["capabilities"]["folders"])
        expected = {
            "terabox.com", "1024tera.com", "1024terabox.com", "teraboxapp.com", "teraboxlink.com",
            "nephobox.com", "4funbox.com", "mirrobox.com", "momerybox.com", "freeterabox.com",
        }
        self.assertTrue(expected.issubset(set(manifest["hosts"])))
        self.assertTrue(expected.issubset(set(manifest["permissions"]["hosts"])))

    def test_mirror_domain_surl_parsing(self) -> None:
        mirrors = [
            ("https://terabox.com/s/1AbCdEfGhI", "terabox.com", "AbCdEfGhI"),
            ("https://www.1024tera.com/s/1XyZ_123-ab", "1024tera.com", "XyZ_123-ab"),
            ("https://1024terabox.com/sharing/link?surl=ShareCode99", "1024terabox.com", "ShareCode99"),
            ("https://teraboxapp.com/s/1AppShare01", "teraboxapp.com", "AppShare01"),
            ("https://teraboxlink.com/s/1LinkShare2", "teraboxlink.com", "LinkShare2"),
            ("https://nephobox.com/s/1NephoShare", "nephobox.com", "NephoShare"),
            ("https://4funbox.com/sharing/init?surl=FourFun88", "4funbox.com", "FourFun88"),
            ("https://mirrobox.com/s/1MirroShare", "mirrobox.com", "MirroShare"),
            ("https://momerybox.com/s/1MomeryShr", "momerybox.com", "MomeryShr"),
            ("https://www.freeterabox.com/s/1FreeTera0", "freeterabox.com", "FreeTera0"),
        ]
        for url, exp_host, exp_surl in mirrors:
            host, surl = self.provider.parse_surl(url)
            self.assertEqual(host, exp_host)
            self.assertEqual(surl, exp_surl)

        with self.assertRaises(ProviderUnavailable):
            self.provider.parse_surl("https://example.com/s/1AbCdEf")

    def test_recursive_folder_enumeration_and_cookie_propagation(self) -> None:
        landing_html = '<html><script>window.jsToken;fn%28%22AABBCCDD11223344%22%29</script></html>'
        root_payload = {
            "errno": 0,
            "share_id": 987654,
            "uk": 123456,
            "list": [
                {"fs_id": "100", "server_filename": "Docs", "path": "/Docs", "isdir": 1, "size": 0},
                {
                    "fs_id": "101", "server_filename": "readme.txt", "path": "/readme.txt",
                    "isdir": 0, "size": 2048, "dlink": "https://d.1024tera.com/file/readme.txt",
                },
            ],
        }
        sub_payload = {
            "errno": 0,
            "share_id": 987654,
            "uk": 123456,
            "list": [
                {
                    "fs_id": "201", "server_filename": "guide.pdf", "path": "/Docs/guide.pdf",
                    "isdir": 0, "size": 65536, "dlink": "https://d.1024tera.com/file/guide.pdf",
                },
            ],
        }

        calls: list[tuple[str, dict]] = []

        def fake_get(url: str, headers: dict | None = None, **_kwargs):
            calls.append((url, dict(headers or {})))
            if "/sharing/link" in url:
                return _FakeResponse(landing_html, headers={"set-cookie": "browserid=br123; Path=/"})
            if "root=1" in url:
                return _FakeResponse(root_payload)
            if "dir=%2FDocs" in url:
                return _FakeResponse(sub_payload)
            raise AssertionError(f"Unexpected URL: {url}")

        with patch.object(self.provider.http_client, "get", side_effect=fake_get):
            items = self.hooks.enumerate({
                "url": "https://terabox.com/s/1FolderTest99",
                "secrets": {"cookies": {"ndus": "TEST_NDUS_VAL"}},
            })

        self.assertEqual(len(items), 3)
        folder, nested_file, root_file = items
        self.assertEqual(folder["metadata"]["type"], "folder")
        self.assertEqual(folder["metadata"]["mode"], "tree")
        self.assertEqual(folder["relative_path"], "Docs")
        self.assertIsNone(folder["direct_url"])

        self.assertEqual(root_file["metadata"]["type"], "file")
        self.assertEqual(root_file["relative_path"], "readme.txt")
        self.assertEqual(root_file["size"], 2048)
        self.assertEqual(root_file["direct_url"], "https://d.1024tera.com/file/readme.txt")

        self.assertEqual(nested_file["metadata"]["type"], "file")
        self.assertEqual(nested_file["metadata"]["fs_id"], "201")
        self.assertEqual(nested_file["relative_path"], "Docs/guide.pdf")
        self.assertEqual(nested_file["parent_id"], "folder:100")
        self.assertEqual(nested_file["size"], 65536)
        self.assertEqual(nested_file["cookies"]["ndus"], "TEST_NDUS_VAL")
        self.assertEqual(nested_file["cookies"]["browserid"], "br123")
        self.assertIn("jsToken=AABBCCDD11223344", calls[1][0])
        self.assertIn("ndus=TEST_NDUS_VAL", calls[1][1]["Cookie"])

    def test_single_file_resolve_and_refresh(self) -> None:
        landing_html = '<html>fn("DEADBEEF0011")</html>'
        file_payload = {
            "errno": 0,
            "share_id": 555,
            "uk": 777,
            "list": [{
                "fs_id": "9001", "server_filename": "archive.zip", "path": "/archive.zip",
                "isdir": 0, "size": 1048576, "dlink": "https://d.1024tera.com/file/archive.zip",
            }],
        }

        def fake_get(url: str, **_kwargs):
            return _FakeResponse(landing_html if "/sharing/link" in url else file_payload)

        with patch.object(self.provider.http_client, "get", side_effect=fake_get):
            resolved = self.hooks.resolve({
                "url": "https://1024terabox.com/s/1SingleFile77",
                "secrets": {"cookies": "ndus=COOKIE_STR_NDUS; lang=en"},
            })
            refreshed = self.hooks.refresh({
                "item": {"source_url": "https://1024terabox.com/s/1SingleFile77", "item_id": "9001"},
                "secrets": {"ndus": "COOKIE_STR_NDUS"},
            })

        self.assertEqual(len(resolved), 1)
        item = resolved[0]
        self.assertEqual(item["display_name"], "archive.zip")
        self.assertEqual(item["direct_url"], "https://d.1024tera.com/file/archive.zip")
        self.assertIn("Referer", item["headers"])
        self.assertIn("User-Agent", item["headers"])
        self.assertEqual(item["cookies"]["ndus"], "COOKIE_STR_NDUS")
        self.assertEqual(refreshed[0]["item_id"], "9001")

    def test_cookie_gated_errnos_and_missing_dlink_raise_needs_user(self) -> None:
        landing_html = '<html>fn%28%2211223344%22%29</html>'
        for code in (-1, 400141, 9013, 460030):
            with self.subTest(errno=code):
                def fake_get(url: str, _code=code, **_kwargs):
                    if "/sharing/link" in url:
                        return _FakeResponse(landing_html)
                    return _FakeResponse({"errno": _code, "errmsg": "need verify"})

                with patch.object(self.provider.http_client, "get", side_effect=fake_get):
                    with self.assertRaises(NeedsUser) as ctx:
                        self.provider.resolve("https://terabox.com/s/1AuthGate11")
                self.assertIn("ndus", str(ctx.exception))
                self.assertIn("MossDL Capture", str(ctx.exception))

        # Missing dlink on an otherwise valid listing should also raise NeedsUser
        no_dlink_payload = {
            "errno": 0,
            "list": [{"fs_id": "55", "server_filename": "video.mp4", "path": "/video.mp4", "isdir": 0, "size": 999}],
        }
        with patch.object(
            self.provider.http_client,
            "get",
            side_effect=lambda url, **kw: _FakeResponse(landing_html if "/sharing/link" in url else no_dlink_payload),
        ):
            with self.assertRaises(NeedsUser) as ctx:
                self.provider.resolve("https://terabox.com/s/1NoDlink11")
        self.assertIn("ndus", str(ctx.exception))

    def test_expired_and_404_share_handling(self) -> None:
        landing_html = '<html>fn%28%2211223344%22%29</html>'
        for code in (105, -7):
            with self.subTest(errno=code):
                with patch.object(
                    self.provider.http_client,
                    "get",
                    side_effect=lambda url, _c=code, **kw: _FakeResponse(landing_html if "/sharing/link" in url else {"errno": _c}),
                ):
                    with self.assertRaises(ProviderMappedError) as ctx:
                        self.provider.enumerate("https://terabox.com/s/1ExpiredShare")
                self.assertEqual(ctx.exception.category, "not_found")
                self.assertEqual(ctx.exception.status_code, 404)

        with patch.object(self.provider.http_client, "get", return_value=_FakeResponse("Not Found", status=404)):
            with self.assertRaises(ProviderMappedError) as ctx:
                self.provider.enumerate("https://terabox.com/s/1Http404Share")
        self.assertEqual(ctx.exception.category, "not_found")
        self.assertEqual(ctx.exception.status_code, 404)

    def test_password_and_rate_limit_mapping(self) -> None:
        landing_html = '<html>fn%28%2211223344%22%29</html>'
        with patch.object(
            self.provider.http_client,
            "get",
            side_effect=lambda url, **kw: _FakeResponse(landing_html if "/sharing/link" in url else {"errno": -12}),
        ):
            with self.assertRaises(NeedsUser) as ctx:
                self.provider.enumerate("https://terabox.com/s/1PwdShare")
        self.assertEqual(ctx.exception.action, "password")

        with patch.object(self.provider.http_client, "get", return_value=_FakeResponse("Too Many Requests", status=429)):
            with self.assertRaises(ProviderMappedError) as ctx:
                self.provider.enumerate("https://terabox.com/s/1RateLimit")
        self.assertEqual(ctx.exception.category, "rate_limited")


if __name__ == "__main__":
    unittest.main()

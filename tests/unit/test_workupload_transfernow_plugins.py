from __future__ import annotations

import importlib.util
import json
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch

from engine.errors import NeedsUser, ProviderMappedError, ProviderUnavailable
from engine.plugins import PluginRegistry

PLUGINS_ROOT = Path(__file__).resolve().parents[2] / "plugins"


def _load_hooks(plugin_id: str):
    path = PLUGINS_ROOT / plugin_id / "hooks.py"
    spec = importlib.util.spec_from_file_location(f"test_{plugin_id}_hooks", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeResponse:
    def __init__(self, body: str | bytes, status: int = 200, headers: dict[str, str] | None = None, url: str = "") -> None:
        self._body = body.encode("utf-8") if isinstance(body, str) else body
        self.status = status
        self._url = url
        self.headers = Message()
        for k, v in (headers or {}).items():
            self.headers[k] = v

    def read(self, _limit: int = -1) -> bytes:
        return self._body

    def geturl(self) -> str:
        return self._url


class PluginDiscoveryTests(unittest.TestCase):
    def test_registry_discovers_both_plugins(self) -> None:
        reg = PluginRegistry([PLUGINS_ROOT])
        self.assertEqual(reg.detect_provider("https://workupload.com/file/abc123"), "workupload")
        self.assertEqual(reg.detect_provider("https://workupload.com/archive/xyz789"), "workupload")
        self.assertEqual(reg.detect_provider("https://www.transfernow.net/dl/20261206AbCdEfGh/secret12"), "transfernow")
        self.assertEqual(reg.detect_provider("https://transfernow.net/en/dl/20261206AbCdEfGh"), "transfernow")
        for pid in ("workupload", "transfernow"):
            for op in ("enumerate", "resolve", "refresh"):
                self.assertTrue(reg.has_operation(pid, op), f"{pid} missing {op}")


class WorkuploadPluginTests(unittest.TestCase):
    def setUp(self) -> None:
        self.hooks = _load_hooks("workupload")

    def test_single_file_enumerate_resolve_and_refresh(self) -> None:
        file_html = """
        <html><head><title>Download report.pdf - workupload</title></head><body>
          <table>
            <tr><td>File name</td><td>report.pdf</td></tr>
            <tr><td>File Size</td><td>2.5 MB</td></tr>
          </table>
        </body></html>
        """
        api_json = json.dumps({"success": True, "data": {"url": "https://cdn01.workupload.com/download/abc123"}})

        def fake_get(url: str, **kwargs):
            if url == "https://workupload.com/file/abc123":
                return _FakeResponse(file_html, headers={"Set-Cookie": "token=tok_xyz; Path=/; HttpOnly"})
            if url == "https://workupload.com/start/abc123":
                self.assertIn("token=tok_xyz", kwargs["headers"].get("Cookie", ""))
                return _FakeResponse("<html>OK</html>")
            if url == "https://workupload.com/api/file/getDownloadServer/abc123":
                self.assertEqual(kwargs["headers"].get("X-Requested-With"), "XMLHttpRequest")
                return _FakeResponse(api_json)
            raise AssertionError(f"Unexpected URL: {url}")

        with patch("engine.http_client.get", side_effect=fake_get):
            tree = self.hooks.enumerate({"url": "https://workupload.com/file/abc123", "secrets": {}})
            self.assertEqual(len(tree), 1)
            self.assertEqual(tree[0]["display_name"], "report.pdf")
            self.assertEqual(tree[0]["size"], int(2.5 * 1024 * 1024))
            self.assertIsNone(tree[0]["direct_url"])
            self.assertEqual(tree[0]["metadata"]["type"], "file")

            resolved = self.hooks.resolve({"url": "https://workupload.com/file/abc123", "secrets": {}})
            self.assertEqual(len(resolved), 1)
            self.assertEqual(resolved[0]["direct_url"], "https://cdn01.workupload.com/download/abc123")
            self.assertEqual(resolved[0]["cookies"].get("token"), "tok_xyz")

            refreshed = self.hooks.refresh({"item": {"source_url": "https://workupload.com/file/abc123"}, "secrets": {}})
            self.assertEqual(refreshed[0]["direct_url"], "https://cdn01.workupload.com/download/abc123")

    def test_archive_enumerate_and_selective_resolve(self) -> None:
        archive_html = """
        <html><head><title>Project Pack - workupload</title></head><body>
          <h1>Project Pack</h1>
          <table>
            <tr><td><a href="/file/f001">alpha.zip</a></td><td>10 MB</td></tr>
            <tr><td><a href="/file/f002">beta.png</a></td><td>512 KB</td></tr>
          </table>
        </body></html>
        """

        def fake_get(url: str, **kwargs):
            if url == "https://workupload.com/archive/arch99":
                return _FakeResponse(archive_html, headers={"Set-Cookie": "token=arch_tok; Path=/"})
            if url == "https://workupload.com/start/f001":
                return _FakeResponse("<html>start</html>")
            if url == "https://workupload.com/api/file/getDownloadServer/f001":
                return _FakeResponse(json.dumps({"success": True, "data": {"url": "https://cdn.workupload.com/dl/f001"}}))
            if url == "https://workupload.com/start/f002":
                return _FakeResponse("<html>start</html>")
            if url == "https://workupload.com/api/file/getDownloadServer/f002":
                return _FakeResponse(json.dumps({"success": True, "data": {"url": "https://cdn.workupload.com/dl/f002"}}))
            raise AssertionError(f"Unexpected URL: {url}")

        with patch("engine.http_client.get", side_effect=fake_get):
            tree = self.hooks.enumerate({"url": "https://workupload.com/archive/arch99", "secrets": {}})
            self.assertEqual(len(tree), 3)
            self.assertEqual(tree[0]["metadata"]["type"], "folder")
            self.assertEqual(tree[0]["item_id"], "folder:arch99")
            self.assertEqual(tree[1]["display_name"], "alpha.zip")
            self.assertEqual(tree[1]["parent_id"], "folder:arch99")
            self.assertEqual(tree[1]["relative_path"], "Project Pack/alpha.zip")
            self.assertEqual(tree[1]["size"], 10 * 1024 * 1024)
            self.assertEqual(tree[2]["display_name"], "beta.png")
            self.assertEqual(tree[2]["size"], 512 * 1024)

            selected = self.hooks.resolve({
                "url": "https://workupload.com/archive/arch99",
                "secrets": {"selected_item_ids": ["f002"]},
            })
            self.assertEqual(len(selected), 1)
            self.assertEqual(selected[0]["item_id"], "f002")
            self.assertEqual(selected[0]["direct_url"], "https://cdn.workupload.com/dl/f002")

            with self.assertRaises(NeedsUser) as ctx:
                self.hooks.resolve({"url": "https://workupload.com/archive/arch99", "secrets": {"selected_item_ids": []}})
            self.assertEqual(ctx.exception.action, "file_selection")

    def test_error_mapping_not_found_captcha_password_rate_limit(self) -> None:
        with patch("engine.http_client.get", return_value=_FakeResponse("File not found", status=404)):
            with self.assertRaises(ProviderMappedError) as ctx:
                self.hooks.enumerate({"url": "https://workupload.com/file/dead1", "secrets": {}})
            self.assertEqual(ctx.exception.category, "not_found")
            self.assertEqual(ctx.exception.status_code, 404)

        pow_html = '<html><head><title>workupload - Are you a human?</title></head><body>url: "/puzzle"</body></html>'
        with patch("engine.http_client.get", return_value=_FakeResponse(pow_html, status=200)):
            with self.assertRaises(NeedsUser) as ctx:
                self.hooks.enumerate({"url": "https://workupload.com/file/bot1", "secrets": {}})
            self.assertEqual(ctx.exception.action, "captcha")

        pw_html = '<html><body><form><input type="password" name="password" /></form></body></html>'
        with patch("engine.http_client.get", return_value=_FakeResponse(pw_html, status=200)):
            with self.assertRaises(NeedsUser) as ctx:
                self.hooks.enumerate({"url": "https://workupload.com/file/pw1", "secrets": {}})
            self.assertEqual(ctx.exception.action, "password")

        with patch("engine.http_client.get", return_value=_FakeResponse("Too many requests", status=429)):
            with self.assertRaises(ProviderMappedError) as ctx:
                self.hooks.resolve({"url": "https://workupload.com/file/rl1", "secrets": {}})
            self.assertEqual(ctx.exception.category, "rate_limited")
            self.assertEqual(ctx.exception.status_code, 429)


class TransferNowPluginTests(unittest.TestCase):
    def setUp(self) -> None:
        self.hooks = _load_hooks("transfernow")

    def test_web_ssr_next_data_enumerate_and_resolve(self) -> None:
        payload = {
            "props": {
                "pageProps": {
                    "transfer": {
                        "transferId": "20261206AbCdEfGh",
                        "subject": "Design Assets",
                        "files": [
                            {"id": "f1", "name": "logo.svg", "size": 4096, "relativePath": "icons/logo.svg", "downloadUrl": "https://storage.transfernow.net/f1"},
                            {"id": "f2", "name": "guide.pdf", "size": 1048576, "downloadUrl": "https://storage.transfernow.net/f2"},
                        ],
                    }
                }
            }
        }
        html_page = f'<html><body><script id="__NEXT_DATA__" type="application/json">{json.dumps(payload)}</script></body></html>'
        url = "https://www.transfernow.net/dl/20261206AbCdEfGh/secret99"

        with patch("engine.http_client.get", return_value=_FakeResponse(html_page, url=url)):
            tree = self.hooks.enumerate({"url": url, "secrets": {}})
            self.assertEqual(len(tree), 3)
            self.assertEqual(tree[0]["metadata"]["type"], "folder")
            self.assertEqual(tree[0]["display_name"], "Design Assets")
            self.assertEqual(tree[1]["relative_path"], "Design Assets/icons/logo.svg")
            self.assertEqual(tree[1]["size"], 4096)
            self.assertIsNone(tree[1]["direct_url"])
            self.assertEqual(tree[2]["relative_path"], "Design Assets/guide.pdf")

            resolved = self.hooks.resolve({"url": url, "secrets": {"selected_item_ids": "f1"}})
            self.assertEqual(len(resolved), 1)
            self.assertEqual(resolved[0]["direct_url"], "https://storage.transfernow.net/f1")
            self.assertEqual(resolved[0]["headers"].get("Referer"), "https://www.transfernow.net")

    def test_web_rsc_next_f_extraction(self) -> None:
        transfer_obj = {
            "transferId": "20261206Rsc12345",
            "title": "RSC Bundle",
            "files": [{"id": "r1", "name": "clip.mp4", "size": 2048, "url": "https://storage.transfernow.net/r1"}],
        }
        escaped = json.dumps(f'12:{json.dumps(transfer_obj)}')[1:-1]
        html_page = f'<html><script>self.__next_f.push([1,"{escaped}"])</script></html>'
        url = "https://www.transfernow.net/dl/20261206Rsc12345"

        with patch("engine.http_client.get", return_value=_FakeResponse(html_page, url=url)):
            resolved = self.hooks.resolve({"url": url, "secrets": {}})
            self.assertEqual(len(resolved), 1)
            self.assertEqual(resolved[0]["display_name"], "clip.mp4")
            self.assertEqual(resolved[0]["direct_url"], "https://storage.transfernow.net/r1")

    def test_api_v1_enumerate_resolve_and_refresh(self) -> None:
        transfer_json = json.dumps({
            "transferId": "20261206Api12345",
            "subject": "API Pack",
            "files": [
                {"id": "a1", "name": "one.bin", "size": 100},
                {"id": "a2", "name": "two.bin", "size": 200},
            ],
        })

        def fake_get(url: str, **kwargs):
            self.assertEqual(kwargs["headers"].get("x-api-key"), "tn_secret_key")
            if url == "https://api.transfernow.net/v1/transfers/20261206Api12345":
                return _FakeResponse(transfer_json)
            if url == "https://api.transfernow.net/v1/transfers/20261206Api12345/files/a1?password=pw123":
                return _FakeResponse(json.dumps({"url": "https://storage-prod.transfernow.net/a1"}))
            if url == "https://api.transfernow.net/v1/transfers/20261206Api12345/files/a2?password=pw123":
                return _FakeResponse(json.dumps({"url": "https://storage-prod.transfernow.net/a2"}))
            raise AssertionError(f"Unexpected URL: {url}")

        secrets = {"api_key": "tn_secret_key", "password": "pw123"}
        share_url = "https://www.transfernow.net/dl/20261206Api12345"
        with patch("engine.http_client.get", side_effect=fake_get):
            tree = self.hooks.enumerate({"url": share_url, "secrets": secrets})
            self.assertEqual(len(tree), 3)
            self.assertEqual(tree[0]["metadata"]["type"], "folder")

            resolved = self.hooks.resolve({"url": share_url, "secrets": secrets})
            self.assertEqual([r["direct_url"] for r in resolved], [
                "https://storage-prod.transfernow.net/a1",
                "https://storage-prod.transfernow.net/a2",
            ])

            refreshed = self.hooks.refresh({"item": {"source_url": share_url}, "secrets": secrets})
            self.assertEqual(len(refreshed), 2)

    def test_error_mapping_not_found_password_captcha_invalid_url(self) -> None:
        not_found_resp = _FakeResponse("<title>Transfer not found – TransferNow</title>", url="https://www.transfernow.net/en/d/notfound")
        with patch("engine.http_client.get", return_value=not_found_resp):
            with self.assertRaises(ProviderMappedError) as ctx:
                self.hooks.enumerate({"url": "https://www.transfernow.net/dl/missing123", "secrets": {}})
            self.assertEqual(ctx.exception.category, "not_found")
            self.assertEqual(ctx.exception.status_code, 404)

        pw_resp = _FakeResponse('<html><body>{"isPasswordProtected":true}</body></html>', url="https://www.transfernow.net/dl/pw123")
        with patch("engine.http_client.get", return_value=pw_resp):
            with self.assertRaises(NeedsUser) as ctx:
                self.hooks.enumerate({"url": "https://www.transfernow.net/dl/pw123", "secrets": {}})
            self.assertEqual(ctx.exception.action, "password")

        cap_resp = _FakeResponse('<div class="cf-turnstile"></div>', url="https://www.transfernow.net/dl/cap123")
        with patch("engine.http_client.get", return_value=cap_resp):
            with self.assertRaises(NeedsUser) as ctx:
                self.hooks.enumerate({"url": "https://www.transfernow.net/dl/cap123", "secrets": {}})
            self.assertEqual(ctx.exception.action, "captcha")

        with self.assertRaises(ProviderUnavailable):
            self.hooks.enumerate({"url": "https://example.com/dl/abc", "secrets": {}})


if __name__ == "__main__":
    unittest.main()

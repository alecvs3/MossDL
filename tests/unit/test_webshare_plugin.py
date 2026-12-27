from __future__ import annotations

import importlib.util
import io
import sys
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from engine.errors import NeedsUser, ProviderMappedError

ROOT = Path(__file__).resolve().parents[2]
PROVIDER_PATH = ROOT / "plugins" / "webshare" / "provider.py"


def _load_webshare():
    spec = importlib.util.spec_from_file_location("webshare_provider_test", PROVIDER_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class _FakeResp:
    def __init__(self, body: str, status: int = 200) -> None:
        self._buf = io.BytesIO(body.encode("utf-8"))
        self.status = status

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class TestWebsharePlugin(unittest.TestCase):
    def setUp(self) -> None:
        self.ws = _load_webshare()
        self.ws.clear_token_cache()

    def test_md5crypt_and_hash_password_match_openssl_vectors(self) -> None:
        # Verified against `openssl passwd -1` and passlib md5_crypt vectors
        vectors = [
            ("password", "saltsalt", "$1$saltsalt$qjXMvbEw8oaL.CzflDtaK/"),
            ("a", "ab", "$1$ab$NM4FR4Dl/CzoTSJTd3YJ3."),
            ("x", "", "$1$$LP5.V3ajGqHDdXW6XwZQy."),
            ("", "dOHYPKoP", "$1$dOHYPKoP$tnxS1T8Q6VVn3kpV8cN6o."),
            ("password", "$1$saltsalt$whatever", "$1$saltsalt$qjXMvbEw8oaL.CzflDtaK/"),
            ("password", "saltsaltEXTRA", "$1$saltsalt$qjXMvbEw8oaL.CzflDtaK/"),
            ("longer password with spaces and ünïcödé 🎉", "12345678", "$1$12345678$XZpXhXXqJ6uV6Y0g11t/Y0"),
        ]
        for pw, salt, expected in vectors:
            with self.subTest(pw=pw, salt=salt):
                self.assertEqual(self.ws.md5crypt(pw, salt), expected)
        hashed, digest = self.ws.hash_password("someone", "password", "saltsalt")
        self.assertEqual(hashed, "8f3315e7ab76ef346454e2f25a8560d66c593dc3")
        self.assertEqual(digest, "707b0f2eab3df7b14f7164889c225054")

    def test_parse_webshare_url_variants(self) -> None:
        cases = [
            ("https://webshare.cz/#/file/k7VxLM4zK5/vostrej-kralik-jpg", ("file", "k7VxLM4zK5")),
            ("https://webshare.cz/#!/file/k7VxLM4zK5", ("file", "k7VxLM4zK5")),
            ("https://www.webshare.cz/file/k7VxLM4zK5/sample-zip", ("file", "k7VxLM4zK5")),
            ("https://en.webshare.cz/#/folder/Fld123ABC/my-folder", ("folder", "Fld123ABC")),
            ("https://webshare.cz/folder/Fld123ABC", ("folder", "Fld123ABC")),
            ("https://webshare.cz/api/file/k7VxLM4zK5", None),
            ("https://example.com/#/file/k7VxLM4zK5", None),
        ]
        for url, expected in cases:
            with self.subTest(url=url):
                self.assertEqual(self.ws.parse_webshare_url(url), expected)

    def test_anonymous_resolve_returns_direct_item(self) -> None:
        calls: list[tuple[str, dict[str, list[str]]]] = []

        def fake_urlopen(req, timeout=20.0):
            body = urllib.parse.parse_qs((req.data or b"").decode("utf-8"))
            calls.append((req.full_url, body))
            if req.full_url.endswith("/file_info/"):
                return _FakeResp(
                    "<response><status>OK</status><name>vostrej-kralik.jpg</name>"
                    "<size>204800</size><type>image/jpeg</type><available>1</available><removed>0</removed></response>"
                )
            if req.full_url.endswith("/file_link/"):
                return _FakeResp(
                    "<response><status>OK</status><link>https://free.dl1.webshare.cz/abc/vostrej-kralik.jpg</link></response>"
                )
            raise AssertionError(f"Unexpected URL: {req.full_url}")

        with mock.patch("engine.route_http.urlopen", side_effect=fake_urlopen):
            items = self.ws.resolve("https://webshare.cz/#/file/k7VxLM4zK5/vostrej-kralik-jpg")

        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].display_name, "vostrej-kralik.jpg")
        self.assertEqual(items[0].size, 204800)
        self.assertEqual(items[0].direct_url, "https://free.dl1.webshare.cz/abc/vostrej-kralik.jpg")
        self.assertEqual(items[0].provider, "webshare")
        self.assertFalse(items[0].metadata["vip"])

    def test_vip_login_reauths_once_on_free_mirror_and_never_sends_account_password_to_file_api(self) -> None:
        link_calls = 0
        seen_file_params: list[dict[str, list[str]]] = []

        def fake_urlopen(req, timeout=20.0):
            nonlocal link_calls
            params = urllib.parse.parse_qs((req.data or b"").decode("utf-8"))
            url = req.full_url
            if url.endswith("/salt/"):
                return _FakeResp("<response><status>OK</status><salt>ab12cd34</salt></response>")
            if url.endswith("/login/"):
                expected_hash, expected_digest = self.ws.hash_password("alice", "s3cr3t!", "ab12cd34")
                self.assertEqual(params["password"][0], expected_hash)
                self.assertEqual(params["digest"][0], expected_digest)
                return _FakeResp(f"<response><status>OK</status><token>tok_{link_calls}</token></response>")
            if url.endswith("/user_data/"):
                return _FakeResp("<response><status>OK</status><id>1</id><username>alice</username><vip>1</vip><vip_days>30</vip_days></response>")
            if url.endswith("/file_info/"):
                seen_file_params.append(params)
                return _FakeResp("<response><status>OK</status><name>movie.mkv</name><size>999</size><available>1</available><removed>0</removed></response>")
            if url.endswith("/file_link/"):
                seen_file_params.append(params)
                link_calls += 1
                if link_calls == 1:
                    return _FakeResp("<response><status>OK</status><link>https://free.dl9.webshare.cz/slow/movie.mkv</link></response>")
                return _FakeResp("<response><status>OK</status><link>https://vip02.webshare.cz/fast/movie.mkv</link></response>")
            raise AssertionError(f"Unexpected URL: {url}")

        with mock.patch("engine.route_http.urlopen", side_effect=fake_urlopen):
            items = self.ws.resolve(
                "https://webshare.cz/#/file/k7VxLM4zK5",
                {"username": "alice", "password": "s3cr3t!"},
            )

        self.assertEqual(link_calls, 2)
        self.assertEqual(items[0].direct_url, "https://vip02.webshare.cz/fast/movie.mkv")
        self.assertTrue(items[0].metadata["vip"])
        # Account password must NEVER be sent as file password to file_info / file_link
        for p in seen_file_params:
            self.assertNotIn("password", p)

    def test_password_protected_and_removed_files_raise_typed_errors(self) -> None:
        with mock.patch(
            "engine.route_http.urlopen",
            return_value=_FakeResp("<response><status>OK</status><name>locked.zip</name><size>10</size><available>1</available><removed>0</removed><password>1</password></response>"),
        ):
            with self.assertRaises(NeedsUser):
                self.ws.resolve("https://webshare.cz/#/file/LOCK123")

        with mock.patch(
            "engine.route_http.urlopen",
            return_value=_FakeResp("<response><status>OK</status><name>gone.zip</name><size>10</size><available>0</available><removed>1</removed><removal_reason>DMCA</removal_reason></response>"),
        ):
            with self.assertRaises(ProviderMappedError) as ctx:
                self.ws.resolve("https://webshare.cz/#/file/GONE123")
            self.assertEqual(ctx.exception.category, "file_not_found")

        # FILE_LINK_FATAL_4 ("File temporarily unavailable.") maps to transient_network (503) with VIP hint when anonymous
        def fake_temp_unavail(req, timeout=20.0):
            if req.full_url.endswith("/file_info/"):
                return _FakeResp("<response><status>OK</status><name>a.jpg</name><size>10</size><available>1</available><removed>0</removed></response>")
            return _FakeResp("<response><status>FATAL</status><code>FILE_LINK_FATAL_4</code><message>File temporarily unavailable.</message></response>")

        with mock.patch("engine.route_http.urlopen", side_effect=fake_temp_unavail):
            with self.assertRaises(ProviderMappedError) as ctx2:
                self.ws.resolve("https://webshare.cz/#/file/TMP123")
            self.assertEqual(ctx2.exception.category, "transient_network")
            self.assertIn("VIP account", str(ctx2.exception))

    def test_folder_enumeration_and_authenticate(self) -> None:
        def fake_urlopen(req, timeout=20.0):
            if req.full_url.endswith("/folder/"):
                return _FakeResp(
                    "<response><status>OK</status>"
                    "<file><ident>idOne1</ident><name>part1.rar</name><size>100</size></file>"
                    "<file><ident>idTwo2</ident><name>part2.rar</name><size>200</size></file>"
                    "</response>"
                )
            if req.full_url.endswith("/salt/"):
                return _FakeResp("<response><status>OK</status><salt>12345678</salt></response>")
            if req.full_url.endswith("/login/"):
                return _FakeResp("<response><status>OK</status><token>tok_ok</token></response>")
            if req.full_url.endswith("/user_data/"):
                return _FakeResp("<response><status>OK</status><username>bob</username><vip>1</vip><vip_days>14</vip_days></response>")
            raise AssertionError(f"Unexpected URL: {req.full_url}")

        with mock.patch("engine.route_http.urlopen", side_effect=fake_urlopen):
            items = self.ws.resolve("https://webshare.cz/#/folder/FLDR1")
            auth = self.ws.authenticate({"username": "bob", "password": "pw"})

        self.assertEqual([i.display_name for i in items], ["part1.rar", "part2.rar"])
        self.assertEqual(items[0].source_url, "https://webshare.cz/#/file/idOne1")
        self.assertTrue(auth["authenticated"])
        self.assertTrue(auth["vip"])
        self.assertEqual(auth["vip_days"], 14)

    def test_password_protected_file_hashes_via_file_password_salt_with_vip_account(self) -> None:
        seen_file_link_pw: list[str] = []

        def fake_urlopen(req, timeout=20.0):
            params = urllib.parse.parse_qs((req.data or b"").decode("utf-8"))
            url = req.full_url
            if url.endswith("/salt/"):
                return _FakeResp("<response><status>OK</status><salt>acctsalt</salt></response>")
            if url.endswith("/login/"):
                expected_hash, expected_digest = self.ws.hash_password("alice", "acct-secret", "acctsalt")
                self.assertEqual(params["password"][0], expected_hash)
                self.assertEqual(params["digest"][0], expected_digest)
                return _FakeResp("<response><status>OK</status><token>tok_vip</token></response>")
            if url.endswith("/user_data/"):
                return _FakeResp("<response><status>OK</status><id>1</id><username>alice</username><vip>1</vip><vip_days>10</vip_days></response>")
            if url.endswith("/file_info/"):
                return _FakeResp("<response><status>OK</status><name>locked.zip</name><size>50</size><available>1</available><removed>0</removed><password>1</password></response>")
            if url.endswith("/file_password_salt/"):
                self.assertEqual(params["ident"][0], "LOCK123")
                return _FakeResp("<response><status>OK</status><salt>filesalt</salt></response>")
            if url.endswith("/file_link/"):
                seen_file_link_pw.append(params["password"][0])
                return _FakeResp("<response><status>OK</status><link>https://vip01.webshare.cz/fast/locked.zip</link></response>")
            raise AssertionError(f"Unexpected URL: {url}")

        with mock.patch("engine.route_http.urlopen", side_effect=fake_urlopen):
            items = self.ws.resolve(
                "https://webshare.cz/#/file/LOCK123",
                {"username": "alice", "account_password": "acct-secret", "password": "file-unlock-pw"},
            )

        expected_file_hash = self.ws.hash_file_password("file-unlock-pw", "filesalt")
        self.assertEqual(seen_file_link_pw, [expected_file_hash])
        self.assertEqual(items[0].direct_url, "https://vip01.webshare.cz/fast/locked.zip")


if __name__ == "__main__":
    unittest.main()

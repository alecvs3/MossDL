"""Unit, security, and EngineService integration tests for Click'N'Load (CNL / CNL2)."""

from __future__ import annotations

import base64
import http.client
import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlencode

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

from engine.cnl_crypto import (
    CnlCryptoError,
    decrypt_cnl2,
    extract_cnl_key,
    extract_safe_urls,
    parse_passwords,
    sanitize_package_name,
)
from engine.cnl_server import ClickNLoadServer, CnlBatch
from engine.service import EngineService

OFFICIAL_JD_JK = "function f(){ return '31323334353637383930393837363534';}"
OFFICIAL_JD_CRYPTED = "DRurBGEf2ntP7Z0WDkMP8e1ZeK7PswJGeBHCg4zEYXZSE3Qqxsbi5EF1KosgkKQ9SL8qOOUAI+eDPFypAtQS9A=="
OFFICIAL_JD_URL = "http://rapidshare.com/files/285626259/jDownloader.dmg"


def _encrypt_cnl2(plaintext: str, hex_key: str, *, pkcs7: bool = True) -> str:
    key = bytes.fromhex(hex_key)
    raw = plaintext.encode("utf-8")
    if pkcs7:
        padded = pad(raw, 16)
    else:
        rem = len(raw) % 16
        padded = raw + (b"\x00" * (16 - rem) if rem else b"")
    ct = AES.new(key, AES.MODE_CBC, key).encrypt(padded)
    return base64.b64encode(ct).decode("ascii")


def _request(port: int, method: str, path: str, *, body: bytes = b"", headers: dict[str, str] | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        hdrs = {"Host": f"127.0.0.1:{port}"}
        if headers:
            hdrs.update(headers)
        if body and "Content-Length" not in hdrs:
            hdrs["Content-Length"] = str(len(body))
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        return resp.status, dict(resp.getheaders()), resp.read()
    finally:
        conn.close()


class ClickNLoadTests(unittest.TestCase):
    def test_official_jdownloader_cnl2_vector(self) -> None:
        self.assertEqual(decrypt_cnl2(OFFICIAL_JD_CRYPTED, jk=OFFICIAL_JD_JK), OFFICIAL_JD_URL)
        corrupted = OFFICIAL_JD_CRYPTED.replace("+", " ")
        self.assertEqual(decrypt_cnl2(corrupted, jk=OFFICIAL_JD_JK), OFFICIAL_JD_URL)

    def test_cnl2_pkcs7_raw_k_and_obfuscated_jk(self) -> None:
        hex_key = "00112233445566778899aabbccddeeff"
        body = "https://example.org/file1.rar\r\nhttps://example.org/file2.rar"
        crypted = _encrypt_cnl2(body, hex_key, pkcs7=True)

        self.assertEqual(decrypt_cnl2(crypted, k=hex_key), body)
        self.assertEqual(
            extract_cnl_key(jk="function f(){ var a='00112233'; var b='44556677'; return a + b + '8899aabbccddeeff'; }"),
            bytes.fromhex(hex_key),
        )
        rev_hex = hex_key[::-1]
        self.assertEqual(
            extract_cnl_key(jk=f"function f(){{ return '{rev_hex}'.split('').reverse().join(''); }}"),
            bytes.fromhex(hex_key),
        )
        b64_hex = base64.b64encode(hex_key.encode("ascii")).decode("ascii")
        self.assertEqual(
            extract_cnl_key(jk=f"function f(){{ return atob('{b64_hex}'); }}"),
            bytes.fromhex(hex_key),
        )
        codes = ",".join(str(ord(ch)) for ch in hex_key)
        self.assertEqual(
            extract_cnl_key(jk=f"function f(){{ return String.fromCharCode({codes}); }}"),
            bytes.fromhex(hex_key),
        )

    def test_hostile_or_invalid_jk_rejected(self) -> None:
        for bad_jk in (
            "function f(){ while(true){} return '31323334353637383930393837363534'; }",
            "function f(){ return require('child_process').execSync('calc'); }",
            "function f(){ return 'not-a-hex-key'; }",
            "x" * 9000,
        ):
            with self.assertRaises(CnlCryptoError):
                extract_cnl_key(jk=bad_jk)

    def test_url_package_and_password_sanitizers(self) -> None:
        raw = "\n".join([
            "https://cdn.example.com/archive.part1.rar",
            "file:///C:/Windows/System32/cmd.exe",
            "http://127.0.0.1:8787/rpc",
            "http://localhost:9666/flash/add",
            "http://169.254.169.254/latest/meta-data/",
            "javascript:alert(1)",
            "https://user:pass@example.com/secret.zip",
            "# comment line",
            "https://cdn.example.com/archive.part2.rar",
        ])
        urls, skipped = extract_safe_urls(raw)
        self.assertEqual(
            urls,
            [
                "https://cdn.example.com/archive.part1.rar",
                "https://cdn.example.com/archive.part2.rar",
            ],
        )
        self.assertGreaterEqual(skipped, 6)

        self.assertEqual(sanitize_package_name("..\\..\\Startup\\evil"), "Startup evil")
        self.assertEqual(sanitize_package_name("\\\\evil.com\\share"), "evil.com share")
        self.assertEqual(sanitize_package_name("CON"), "_CON")
        self.assertEqual(sanitize_package_name("My Release (2026)"), "My Release (2026)")
        self.assertEqual(parse_passwords(['["pw1", "pw2"]', "null", "undefined", "pw2\npw3"]), ["pw1", "pw2", "pw3"])

    def test_cnl_http_server_endpoints_security_and_port_collision(self) -> None:
        received: list[CnlBatch] = []
        server = ClickNLoadServer(received.append, host="127.0.0.1", port=0)
        status = server.start()
        self.assertTrue(status["running"])
        self.assertEqual(status["state"], "listening")
        port = server.bound_port

        try:
            code, hdrs, body = _request(port, "GET", "/jdcheck.js?_=12345")
            self.assertEqual(code, 200)
            self.assertIn(b"jdownloader=true;", body)
            self.assertEqual(hdrs.get("Access-Control-Allow-Private-Network"), "true")
            self.assertEqual(hdrs.get("Cross-Origin-Resource-Policy"), "cross-origin")

            code, _, body = _request(port, "GET", "/flash/")
            self.assertEqual(code, 200)
            self.assertEqual(body, b"JDownloader\r\n")

            code, hdrs, _ = _request(
                port,
                "OPTIONS",
                "/flash/addcrypted2",
                headers={"Origin": "https://filecrypt.cc", "Access-Control-Request-Private-Network": "true"},
            )
            self.assertEqual(code, 204)
            self.assertEqual(hdrs.get("Access-Control-Allow-Origin"), "https://filecrypt.cc")
            self.assertEqual(hdrs.get("Access-Control-Allow-Private-Network"), "true")

            code, _, _ = _request(port, "GET", "/flash/add?urls=https://example.com/a.zip")
            self.assertEqual(code, 405)

            code, _, _ = _request(port, "GET", "/jdcheck.js", headers={"Host": f"evil.com:{port}"})
            self.assertEqual(code, 403)

            form = urlencode({
                "crypted": OFFICIAL_JD_CRYPTED,
                "jk": OFFICIAL_JD_JK,
                "passwords": "myPassword",
                "source": "https://filecrypt.cc/Container/ABC.html",
                "package": "Game Release",
                "dir": "\\\\evil.com\\smb-leak",
            }).encode("utf-8")
            code, _, body = _request(
                port,
                "POST",
                "/flash/addcrypted2",
                body=form,
                headers={"Content-Type": "application/x-www-form-urlencoded", "Origin": "https://filecrypt.cc"},
            )
            self.assertEqual(code, 200)
            self.assertEqual(body, b"success\r\n")
            self.assertEqual(len(received), 1)
            self.assertEqual(received[0].urls, (OFFICIAL_JD_URL,))
            self.assertEqual(received[0].package, "Game Release")
            self.assertEqual(received[0].origin, "https://filecrypt.cc")
            self.assertEqual(received[0].passwords, ("myPassword",))

            # Immediate duplicate click returns 200 idempotently without re-delivering
            code, _, _ = _request(
                port,
                "POST",
                "/flash/addcrypted2",
                body=form,
                headers={"Content-Type": "application/x-www-form-urlencoded", "Origin": "https://filecrypt.cc"},
            )
            self.assertEqual(code, 200)
            self.assertEqual(len(received), 1)

            # Second server on same port fails cleanly with port_in_use
            second = ClickNLoadServer(lambda _b: None, host="127.0.0.1", port=port)
            second_status = second.start()
            self.assertFalse(second_status["running"])
            self.assertEqual(second_status["state"], "port_in_use")
            second.stop()
        finally:
            server.stop()

    def test_engine_service_cnl_stages_into_linkgrabber_and_propagates_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = EngineService(Path(tmp))
            try:
                self.assertFalse(svc.dispatch("cnl_get_status", {})["running"])
                batch = CnlBatch(
                    urls=("https://example.com/archive.part1.rar", "https://example.com/archive.part2.rar"),
                    package="My CNL Pack",
                    origin="https://filecrypt.cc",
                    source_url="https://filecrypt.cc/Container/123.html",
                    referrer="https://filecrypt.cc/Container/123.html",
                    passwords=("secret-archive-pw",),
                    protocol="cnl2",
                )
                staged = svc._ingest_cnl_batch(batch)
                self.assertEqual(len(staged), 2)
                self.assertEqual(svc.store.list(), [])
                self.assertEqual(svc.dispatch("list_linkgrabber", {})[0]["source"], "cnl")

                created = svc.dispatch("linkgrabber_enqueue", {"ids": [item["id"] for item in staged]})
                self.assertEqual(len(created), 2)
                task0 = svc.store.get(created[0]["id"])
                self.assertIsNotNone(task0)
                assert task0 is not None
                self.assertEqual(task0.folder_path, "My CNL Pack")
                self.assertEqual(task0.referrer, "https://filecrypt.cc/Container/123.html")
                self.assertEqual(task0.browser_context.get("capture_source"), "cnl")
                self.assertEqual(Path(task0.destination).name, "My CNL Pack")
                self.assertIsNotNone(task0.password_ref)
                self.assertEqual(svc.secrets.resolve_operation(task0.password_ref), "secret-archive-pw")

                # Verify ui_settings_update toggles CNL server on & off and persists general.clickNLoad
                svc._cnl_server._port = 0
                updated = svc.dispatch("ui_settings_update", {"settings": {"general": {"clickNLoad": True}}})
                self.assertTrue(updated["settings"]["general"]["clickNLoad"])
                st = svc.dispatch("cnl_get_status", {})
                self.assertTrue(st["enabled"])
                self.assertTrue(st["running"])
                self.assertEqual(st["state"], "listening")

                updated_off = svc.dispatch("ui_settings_update", {"settings": {"general": {"clickNLoad": False}}})
                self.assertFalse(updated_off["settings"]["general"]["clickNLoad"])
                st_off = svc.dispatch("cnl_get_status", {})
                self.assertFalse(st_off["enabled"])
                self.assertFalse(st_off["running"])
            finally:
                svc.close()

    def test_batch_stored_by_the_desktop_shell_keeps_names_folder_and_password(self) -> None:
        # The same row the Rust listener writes, including the title older versions stored.
        details = {"package": "Pack", "origin": "https://site.test", "source_url": None,
                   "referrer": "https://site.test/page", "passwords": ["hunter2"]}
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            service = EngineService(tmp)
            try:
                for name in ("a.bin", "b.bin"):
                    url = f"https://files.test/{name}"
                    service.store.save_link({"id": name, "url": url, "normalized_url": url, "source": "clicknload",
                                             "source_context": json.dumps(details), "title": "Pack"})
                listed = service.dispatch("list_linkgrabber", {})
                self.assertNotIn("hunter2", json.dumps(listed))
                self.assertEqual({row["source_context"] for row in listed}, {"Pack (https://site.test)"})
                tasks = service.dispatch("linkgrabber_enqueue", {})
                self.assertEqual({task["display_name"] for task in tasks}, {"a.bin", "b.bin"})
                for task in tasks:
                    self.assertEqual(Path(task["destination"]).name, "Pack")
                    self.assertTrue(service.store.get(task["id"]).password_ref)
                self.assertEqual(service.store.link_batch("a.bin")["passwords"], [])
            finally:
                service.close()


if __name__ == "__main__":
    unittest.main()

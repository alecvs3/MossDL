from __future__ import annotations

import os
import ssl
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

import certifi

from engine import route_http, tls


class TestTlsCaBundle(unittest.TestCase):
    def setUp(self) -> None:
        self._orig_ssl = os.environ.get("SSL_CERT_FILE")
        self._orig_req = os.environ.get("REQUESTS_CA_BUNDLE")
        tls.reset_ssl_context_cache()

    def tearDown(self) -> None:
        if self._orig_ssl is None:
            os.environ.pop("SSL_CERT_FILE", None)
        else:
            os.environ["SSL_CERT_FILE"] = self._orig_ssl
        if self._orig_req is None:
            os.environ.pop("REQUESTS_CA_BUNDLE", None)
        else:
            os.environ["REQUESTS_CA_BUNDLE"] = self._orig_req
        tls.reset_ssl_context_cache()

    def test_ca_bundle_falls_back_to_certifi_when_env_missing_or_broken(self) -> None:
        os.environ["SSL_CERT_FILE"] = "/nonexistent/path/to/cacert.pem"
        os.environ.pop("REQUESTS_CA_BUNDLE", None)
        resolved = tls.ensure_ssl_env()
        self.assertEqual(resolved, certifi.where())
        self.assertEqual(os.environ.get("SSL_CERT_FILE"), certifi.where())
        self.assertEqual(os.environ.get("REQUESTS_CA_BUNDLE"), certifi.where())

    def test_ca_bundle_preserves_valid_user_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            custom = Path(tmp) / "custom-ca.pem"
            custom.write_text(Path(certifi.where()).read_text(encoding="utf-8"), encoding="utf-8")
            os.environ["SSL_CERT_FILE"] = str(custom)
            resolved = tls.ensure_ssl_env()
            self.assertEqual(resolved, str(custom))
            self.assertEqual(os.environ.get("SSL_CERT_FILE"), str(custom))

    def test_default_ssl_context_loads_ca_roots_even_when_default_store_empty(self) -> None:
        os.environ.pop("SSL_CERT_FILE", None)
        empty_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.assertEqual(empty_ctx.cert_store_stats().get("x509_ca", 0), 0)
        with mock.patch("engine.tls.ssl.create_default_context", return_value=empty_ctx):
            tls.reset_ssl_context_cache()
            ctx = tls.default_ssl_context()
            self.assertGreaterEqual(ctx.cert_store_stats().get("x509_ca", 0), 50)

    def test_route_http_opener_wires_verified_https_handler(self) -> None:
        os.environ.pop("SSL_CERT_FILE", None)
        with route_http._opener_lock:
            route_http._opener_cache.clear()
        opener = route_http.opener(proxy=None)
        https_handlers = [h for h in opener.handlers if isinstance(h, urllib.request.HTTPSHandler)]
        self.assertEqual(len(https_handlers), 1)
        self.assertIs(https_handlers[0]._context, tls.default_ssl_context())

    def test_route_http_http_proxy_opener_wires_verified_https_handler(self) -> None:
        with route_http._opener_lock:
            route_http._opener_cache.clear()
        opener = route_http.opener(proxy="http://127.0.0.1:8080")
        https_handlers = [h for h in opener.handlers if isinstance(h, urllib.request.HTTPSHandler)]
        self.assertEqual(len(https_handlers), 1)
        self.assertIs(https_handlers[0]._context, tls.default_ssl_context())

    def test_route_http_socks_opener_does_not_bypass_socks_with_plain_https_handler(self) -> None:
        with route_http._opener_lock:
            route_http._opener_cache.clear()
        opener = route_http.opener(proxy="socks5h://127.0.0.1:1080")
        https_handlers = [h for h in opener.handlers if isinstance(h, urllib.request.HTTPSHandler)]
        self.assertEqual(len(https_handlers), 1)
        self.assertEqual(type(https_handlers[0]).__name__, "_RoutedSocksHandler")

    def test_default_ssl_context_loads_system_ca_fallback_in_addition_to_certifi(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_sys_ca = Path(tmp) / "ca-certificates.crt"
            fake_sys_ca.write_text(Path(certifi.where()).read_text(encoding="utf-8"), encoding="utf-8")
            loaded_files: list[str] = []
            real_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            orig_load = real_ctx.load_verify_locations

            def spy_load(*args, **kwargs):
                if kwargs.get("cafile"):
                    loaded_files.append(str(kwargs["cafile"]))
                return orig_load(*args, **kwargs)

            with (
                mock.patch.object(tls, "_SYSTEM_CA_FALLBACKS", (str(fake_sys_ca),)),
                mock.patch("engine.tls.ssl.create_default_context", return_value=real_ctx),
                mock.patch.object(real_ctx, "load_verify_locations", side_effect=spy_load),
            ):
                tls.reset_ssl_context_cache()
                tls.default_ssl_context()
            self.assertIn(str(fake_sys_ca), loaded_files)
            self.assertIn(certifi.where(), loaded_files)


if __name__ == "__main__":
    unittest.main()

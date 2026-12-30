from __future__ import annotations

import os
import ssl
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

import certifi

from engine import archive_backend, route_http, rust_session, tls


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

    def _helper_env(self, module, finder: str, start) -> dict[str, str]:
        """Start a Rust helper and return the environment its process is given."""
        started: list[dict[str, str]] = []

        def spy_popen(*_args, **kwargs):
            started.append(kwargs["env"])
            raise OSError("not started in this test")

        with (
            mock.patch.object(module, finder, return_value=Path("helper")),
            mock.patch.object(module.subprocess, "Popen", side_effect=spy_popen),
            self.assertRaises(OSError),
        ):
            start()
        return started[0]

    def _helper_envs(self) -> list[dict[str, str]]:
        return [
            self._helper_env(rust_session, "find_transfer_core", rust_session.CoreSession()._start_locked),
            self._helper_env(archive_backend, "find_archive_worker",
                             lambda: archive_backend.ArchiveBackend().call("probe", {})),
        ]

    def test_rust_helpers_use_the_system_store_not_our_injected_bundle(self) -> None:
        # rustls reads only SSL_CERT_FILE when it is set, so passing certifi on
        # hides a private CA installed in the Linux system store (#22).
        for user_value in (None, "/nonexistent/ca.pem"):
            with self.subTest(user_value=user_value), tempfile.TemporaryDirectory() as tmp:
                system_store = Path(tmp) / "ca-certificates.crt"
                system_store.write_text("system", encoding="utf-8")
                for key in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
                    os.environ.pop(key, None)
                    if user_value:
                        os.environ[key] = user_value
                tls.ensure_ssl_env()
                self.assertEqual(os.environ["SSL_CERT_FILE"], certifi.where())
                with mock.patch.object(tls, "_SYSTEM_CA_FALLBACKS", (str(system_store),)):
                    for env in self._helper_envs():
                        self.assertIsNone(env.get("SSL_CERT_FILE"))
                        self.assertIsNone(env.get("REQUESTS_CA_BUNDLE"))

    def test_rust_helpers_keep_the_users_own_bundle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            custom = Path(tmp) / "custom-ca.pem"
            custom.write_text("custom", encoding="utf-8")
            os.environ["SSL_CERT_FILE"] = str(custom)
            tls.ensure_ssl_env()
            with mock.patch.object(tls, "_SYSTEM_CA_FALLBACKS", (str(custom),)):
                for env in self._helper_envs():
                    self.assertEqual(env.get("SSL_CERT_FILE"), str(custom))

    def test_rust_helpers_keep_our_bundle_when_there_is_no_system_store(self) -> None:
        os.environ.pop("SSL_CERT_FILE", None)
        with mock.patch.object(tls, "_SYSTEM_CA_FALLBACKS", ()):
            tls.ensure_ssl_env()
            for env in self._helper_envs():
                self.assertEqual(env.get("SSL_CERT_FILE"), certifi.where())


if __name__ == "__main__":
    unittest.main()

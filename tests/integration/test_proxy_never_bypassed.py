"""With a proxy selected, no request goes out directly and no credential changes hands."""
from __future__ import annotations

import importlib.util
import re
import socket
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from engine import media_tools, route_http
from engine.gallery_extractor import GalleryExtractor
from engine.providers.generic import GenericProvider
from engine.service import EngineService

ROOT = Path(__file__).resolve().parents[2]


def _serve(test: unittest.TestCase, handler: type[BaseHTTPRequestHandler]) -> int:
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    test.addCleanup(server.server_close)
    test.addCleanup(server.shutdown)
    return server.server_port


class ProxySettingTests(unittest.TestCase):
    """A proxy stored while the engine was asleep is applied, or blocks, at the next start."""

    def boot(self, address: str) -> tuple[EngineService, str | None, str | None]:
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.addCleanup(route_http.set_active_route, "direct", None)
        first = EngineService(Path(temp.name))
        settings = first._ui_settings()
        settings["network"].update(proxy=True, proxyAddr=address)
        first.store.set_setting("ui_settings", settings)
        first.close()
        service = EngineService(Path(temp.name))
        self.addCleanup(service.close)
        return service, route_http._active.proxy, route_http._active.error

    def test_stored_proxy_is_applied_at_start(self) -> None:
        service, proxy, error = self.boot("127.0.0.1:8080")
        self.assertEqual((proxy, error), ("http://127.0.0.1:8080", None))
        self.assertEqual(service.store.get_setting("active_route_profile"), "settings-proxy")

    def test_unusable_stored_proxy_blocks(self) -> None:
        service, proxy, error = self.boot("")
        self.assertIsNone(proxy)
        self.assertTrue(error)
        with self.assertRaises(ValueError):
            service._usable_route_profile(service.store.get_setting("active_route_profile"))


class RouteBypassTests(unittest.TestCase):
    def setUp(self) -> None:
        self.seen: list[str] = []
        seen = self.seen

        class Proxy(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                return

            def refuse(self) -> None:
                seen.append(self.path)
                self.send_error(502)

            do_GET = do_HEAD = do_POST = do_CONNECT = refuse

        self.proxy = f"http://127.0.0.1:{_serve(self, Proxy)}"
        route_http.set_active_route("test-proxy", self.proxy)
        self.addCleanup(route_http.set_active_route, "direct", None)
        self.direct: list[str] = []
        real = socket.getaddrinfo

        def lookup(host, *args, **kwargs):
            if host not in ("127.0.0.1", "localhost"):
                self.direct.append(str(host))
                raise socket.gaierror("blocked by the test")
            return real(host, *args, **kwargs)

        patcher = mock.patch("socket.getaddrinfo", lookup)
        patcher.start()
        self.addCleanup(patcher.stop)

    def through_proxy(self, call) -> None:
        self.seen.clear()
        try:
            call()
        except Exception as exc:  # the proxy refuses everything; only the path taken matters
            self.last_error = exc
        self.assertEqual(self.direct, [])
        self.assertTrue(self.seen, "nothing reached the proxy")

    def plugin(self, name: str):
        folder = ROOT / "plugins" / name
        loose = {"provider", "http_session", "hooks"}
        for module in loose & set(sys.modules):
            del sys.modules[module]
        sys.path.insert(0, str(folder))
        self.addCleanup(lambda: [sys.modules.pop(module, None) for module in loose])
        self.addCleanup(sys.path.remove, str(folder))
        spec = importlib.util.spec_from_file_location("provider", folder / "provider.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules["provider"] = module
        spec.loader.exec_module(module)
        return module

    @unittest.skipUnless(GalleryExtractor().available, "gallery-dl is not installed")
    def test_gallery_dl(self) -> None:
        self.through_proxy(lambda: GalleryExtractor().enumerate("https://imgur.com/a/abcde12"))
        route_http.set_active_route("test-proxy", None, error="tunnel is down")
        with self.assertRaises(route_http.RouteUnavailable):
            GalleryExtractor().enumerate("https://imgur.com/a/abcde12")

    def test_plugins_that_carry_credentials(self) -> None:
        self.through_proxy(lambda: self.plugin("huggingface").enumerate("https://huggingface.co/org/repo", {}))
        self.through_proxy(lambda: self.plugin("onedrive").OneDriveSharePointProvider.resolve("https://1drv.ms/u/s!abc", {}))
        self.through_proxy(lambda: self.plugin("datanodes")._api_result(
            "https://datanodes.to/abc123/f.rar", "abc123", "f.rar", {"api_key": "x"}))

    def test_ffmpeg_stream_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            output, commands = Path(folder) / "v.mp4", []

            def run(command, **_options):
                commands.append(command)
                Path(command[-1]).write_bytes(b"x")

            with mock.patch.object(media_tools, "run_subprocess", run):
                media_tools.run_hls_download({"url": "https://cdn.example/v.m3u8"}, output, "ffmpeg", self.proxy)
                command = commands[0]
                self.assertEqual(command[command.index("-http_proxy") + 1], self.proxy)
                self.assertLess(command.index("-http_proxy"), command.index("-i"))
                with self.assertRaises(route_http.RouteUnavailable):
                    media_tools.run_hls_download({"url": "https://cdn.example/v.m3u8"}, output, "ffmpeg", "socks5h://127.0.0.1:9")
            self.assertEqual(len(commands), 1)

    def test_no_code_opens_urls_outside_the_route_helper(self) -> None:
        # flaresolverr_client talks to the user's own local FlareSolverr.
        allowed = {"route_http.py", "flaresolverr_client.py"}
        offenders = [
            f"{path.relative_to(ROOT)}:{number}"
            for folder in ("engine", "plugins") for path in (ROOT / folder).rglob("*.py") if path.name not in allowed
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
            if re.search(r"urllib\.request\.(urlopen|build_opener|urlretrieve)\(", line)
        ]
        self.assertEqual(offenders, [], "use route_http, so the selected route is honoured")


class RedirectCredentialTests(unittest.TestCase):
    def test_sign_in_headers_stay_on_their_site(self) -> None:
        received: list[dict[str, str]] = []

        class Second(BaseHTTPRequestHandler):
            def log_message(self, *_args) -> None:
                return

            def do_GET(self) -> None:  # noqa: N802
                received.append(dict(self.headers))
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_HEAD = do_GET

        other = f"http://localhost:{_serve(self, Second)}/file.bin"

        class First(Second):
            def do_GET(self) -> None:  # noqa: N802
                self.send_response(302)
                self.send_header("Location", other)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_HEAD = do_GET

        source = f"http://127.0.0.1:{_serve(self, First)}/start"
        request = route_http.urllib.request.Request(source, headers={"Authorization": "Bearer t", "Cookie": "s=1", "X-Kept": "yes"})
        route_http.urlopen(request, timeout=5).close()
        self.assertEqual(received[0].get("X-Kept"), "yes")
        self.assertFalse({"Authorization", "Cookie"} & set(received[0]))
        item = GenericProvider.resolve(source, {"cookies": {"s": "1"}})[0]
        self.assertEqual((item.direct_url, item.cookies), (other, {}))

    def test_same_site(self) -> None:
        self.assertTrue(route_http.same_site("https://www.example.com/a", "https://cdn.example.com/b"))
        self.assertFalse(route_http.same_site("https://example.com", "https://notexample.com"))
        self.assertFalse(route_http.same_site("https://example.com", "https://example.org"))


if __name__ == "__main__":
    unittest.main()

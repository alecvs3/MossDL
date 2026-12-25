"""Small ways the engine used to go silent, wait forever, or bypass the chosen connection."""
import asyncio
import io
import json
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock

from engine import route_http
from engine.db import TaskStore
from engine.flaresolverr_client import FlareSolverrClient
from engine.http_api import create_http_server


class EngineEdgeTests(unittest.TestCase):
    def test_settings_written_by_the_desktop_shell_are_seen(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            store = TaskStore(f"{tmp}/downloads.sqlite3")
            try:
                store.set_setting("engine_paused", False)
                self.assertIs(store.get_setting("engine_paused"), False)
                shell = sqlite3.connect(f"{tmp}/downloads.sqlite3")
                shell.execute("UPDATE settings SET value_json='true' WHERE key='engine_paused'")
                shell.commit()
                shell.close()
                self.assertIs(store.get_setting("engine_paused"), True)
            finally:
                store.close()

    def test_negative_length_is_refused_without_waiting_for_a_body(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            server, service = create_http_server(tmp, port=0, token="t")
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                for length, status in (("-1", b"400"), ("x", b"400"), ("99999999", b"413")):
                    with socket.create_connection(server.server_address, timeout=5) as client:
                        client.sendall(f"POST /rpc HTTP/1.1\r\nHost: x\r\nContent-Length: {length}\r\n\r\n".encode())
                        self.assertEqual(client.recv(200).split()[1], status)
            finally:
                server.shutdown()
                server.server_close()
                service.close()

    def test_background_work_keeps_the_engine_awake(self):
        from engine import clearcote_manager
        from engine.service import EngineService
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            service = EngineService(tmp)
            try:
                self.assertEqual(service.dispatch("engine_background_work", {}), {"work": []})
                with mock.patch.object(clearcote_manager.install_job, "snapshot", return_value={"running": True}):
                    self.assertEqual(service.dispatch("engine_background_work", {}), {"work": ["clearcote"]})
            finally:
                service.close()

    def test_flaresolverr_is_not_used_behind_a_proxy(self):
        client = FlareSolverrClient()
        with mock.patch.object(route_http, "active_proxy", return_value="socks5h://127.0.0.1:1"), \
                mock.patch.object(client, "_post_v1") as post:
            answer = asyncio.run(client.resolve("https://example.test"))
        post.assert_not_called()
        self.assertEqual(answer.status, "error")

    def test_an_answer_that_is_not_json_becomes_an_error(self):
        from engine import service as engine_service
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            for value in (float("nan"), b"raw"):
                output = io.StringIO()
                request = io.StringIO(json.dumps({"jsonrpc": "2.0", "id": 7, "method": "health", "params": {}}) + "\n")
                real = engine_service.EngineService.dispatch
                with mock.patch.object(engine_service.EngineService, "dispatch", lambda self, method, params=None, **kw:
                                       {"value": value} if method == "health" else real(self, method, params or {}, **kw)):
                    engine_service.serve(tmp, input_stream=request, output_stream=output)
                replies = [json.loads(line) for line in output.getvalue().splitlines()]
                reply = next(r for r in replies if r.get("id") == 7)
                self.assertIn("could not be sent", reply["error"]["message"])

    def test_a_download_pauses_when_its_vpn_app_disconnects_and_the_user_wants_that(self):
        from engine.models import DownloadTask
        from engine.service import EngineService
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            service = EngineService(tmp)
            adapters = [{"name": "Mullvad", "description": "WireGuard Tunnel", "status": "Up"}]
            try:
                with mock.patch("engine.routes.detect_system_vpn_adapters", side_effect=lambda **_: list(adapters)):
                    service.dispatch("ui_settings_update", {"settings": {"routes": {"allowDirectFallback": False}}})
                    service.routes.save({"id": "sys-mullvad", "kind": "system_vpn"})
                    ids = {}
                    for route in ("sys-mullvad", "direct"):
                        task = DownloadTask(f"https://example.test/{route}", tmp, state="downloading", route_profile_id=route, backend="rust")
                        service.store.save(task)
                        ids[route] = task.id
                    time.sleep(1.5)
                    self.assertEqual(service.store.get(ids["sys-mullvad"]).state, "downloading")
                    adapters.clear()
                    deadline = time.monotonic() + 10
                    while not service.store.get(ids["sys-mullvad"]).paused_reason and time.monotonic() < deadline:
                        time.sleep(0.05)
                    lost = service.store.get(ids["sys-mullvad"])
                    self.assertEqual(lost.state, "paused")
                    self.assertIn("mullvad is off", lost.paused_reason)
                    self.assertEqual(service.store.get(ids["direct"]).state, "downloading")
            finally:
                service.close()


if __name__ == "__main__":
    unittest.main()

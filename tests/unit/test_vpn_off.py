"""What downloads do while the VPN app behind their route is off, and what a quota may switch."""
import asyncio
import contextlib
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from engine import route_http
from engine.errors import DownloadPaused, QuotaExceeded
from engine.models import DownloadTask, ResolvedItem
from engine.service import EngineService
from tests.chaos.helpers import set_direct_resolver, wait_task_states, wait_until

BODY = b"x" * 300_000
VPN = "sys-expressvpn-usa"
ADAPTER = {"name": "ExpressVPN", "description": "ExpressVPN Tunnel", "status": "Up"}


class VpnOffTests(unittest.TestCase):
    def setUp(self) -> None:
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.requests: list[str] = []
        requests = self.requests

        class Site(BaseHTTPRequestHandler):
            def do_HEAD(self):
                requests.append(self.path)
                self.send_response(200)
                self.send_header("Content-Length", str(len(BODY)))
                self.end_headers()

            def do_GET(self):
                self.do_HEAD()
                self.wfile.write(BODY)

            def log_message(self, *_args):
                pass

        site = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=site.serve_forever, daemon=True).start()
        stack.callback(site.server_close)
        stack.callback(site.shutdown)
        self.url = f"http://127.0.0.1:{site.server_port}/file.bin"
        self.root = stack.enter_context(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        self.adapters = [ADAPTER]
        stack.enter_context(mock.patch("engine.routes.detect_system_vpn_adapters", side_effect=lambda **_: list(self.adapters)))
        self.service = EngineService(self.root)
        stack.callback(self.service.close)
        stack.callback(route_http.set_active_route, "direct", None)
        self.service.routes.save({"id": VPN, "kind": "system_vpn", "region": "ExpressVPN · USA"})
        set_direct_resolver(self.service, lambda url, *_a, **_kw: [
            ResolvedItem("generic", url, "file.bin", size=len(BODY), direct_url=url)])

    def hold(self) -> None:
        self.service.dispatch("ui_settings_update", {"settings": {"routes": {"allowDirectFallback": False}}})

    def start(self, route: str = VPN) -> str:
        task = DownloadTask(self.url, self.root, state="paused", route_profile_id=route)
        self.service.store.save(task)
        self.service.dispatch("resume_task", {"id": task.id})
        return task.id

    def finish(self, task_id: str) -> DownloadTask:
        return wait_task_states(self.service, task_id, {"completed", "failed", "paused", "needs_user"})

    def notes(self) -> list[dict]:
        return [e["payload"] for e in self.service.events.events_since(0, 1000) if e["event_type"] == "VpnOffUsingDirect"]

    def test_downloads_go_without_the_vpn_and_say_so_once(self):
        self.adapters = []
        for _ in range(2):
            task = self.finish(self.start())
            self.assertEqual((task.state, task.route_profile_id), ("completed", VPN), task.error)
        self.assertEqual([n["vpn"] for n in self.notes()], ["ExpressVPN"])

    def test_a_running_download_whose_sockets_die_with_the_vpn_carries_on(self):
        move, attempts = self.service._run_transport, []

        async def transport(*args, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                self.adapters = []
                raise RuntimeError("the socket went away")  # not an error the retry rules know
            return await move(*args, **kwargs)

        self.service._run_transport = transport
        task = self.finish(self.start())
        self.assertEqual((task.state, task.retry_count), ("completed", 0), task.error)
        self.assertEqual(len(self.notes()), 1)

    def test_with_holding_on_nothing_is_sent_and_the_reason_says_why(self):
        self.hold()
        self.adapters = []
        task_id = self.start()
        task = wait_until(lambda: (t := self.service.store.get(task_id)).state == "paused" and t)
        self.assertIn("ExpressVPN is off", task.paused_reason)
        self.assertEqual((self.requests, self.notes()), ([], []))

        self.service.store.set_setting("active_route_profile", VPN)
        self.service._sync_active_route()
        check = route_http.request_check()
        page_may_send = lambda: asyncio.run(check())
        self.assertFalse(page_may_send())
        for send in (lambda: route_http.urlopen(self.url, 2), route_http.curl_proxies, route_http.playwright_proxy):
            with self.assertRaises(route_http.VpnOff):
                send()
        self.assertEqual(self.requests, [])

        self.adapters = [ADAPTER]
        wait_until(page_may_send)
        self.service.dispatch("resume_task", {"id": task_id})
        self.assertEqual(self.finish(task_id).state, "completed")

    def test_with_holding_on_a_drop_pauses_and_keeps_its_reason(self):
        self.hold()
        running = threading.Event()

        async def transport(_backend, _task, _item, _destination, _progress, control, _route):
            running.set()
            while not control.pause.is_set():
                await asyncio.sleep(0.01)
            await asyncio.sleep(0.3)  # the transfer notices the pause after the watcher wrote its reason
            raise DownloadPaused("transfer paused")

        self.service._run_transport = transport
        task_id = self.start()
        self.assertTrue(running.wait(10))
        self.adapters = []
        wait_until(lambda: self.service._futures[task_id].done() and self.service.store.get(task_id).state == "paused")
        wait_until(lambda: any(e["event_type"] == "TaskTransportMetrics" for e in self.service.events.events_since(0, 1000)))
        task = self.service.store.get(task_id)
        self.assertIn("ExpressVPN is off", task.paused_reason)
        self.assertIn("ExpressVPN is off", task.error)

    def quota_on(self, route: str) -> tuple[DownloadTask, mock.Mock]:
        """Run a download that hits a quota on `route`; its next attempt may finish."""
        move, attempts = self.service._run_transport, []

        async def transport(*args, **kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                raise QuotaExceeded("Daily limit reached", "generic")
            return await move(*args, **kwargs)

        self.service._run_transport = transport
        ips = {VPN: "1.1.1.1", "wg-app": "2.2.2.2", "direct": "3.3.3.3"}
        status = {"installed": True, "logged_in": True, "connected": True, "region": "usa", "regions": ["usa", "japan"]}
        with mock.patch.object(self.service.routes, "health", side_effect=lambda rid, **_: {
                "healthy": rid in ips, "public_ip": ips.get(rid)}), \
                mock.patch("engine.vpn_providers.expressvpn.status", return_value=status), \
                mock.patch("engine.vpn_providers.expressvpn.connect", return_value={"connected": True, "region": "japan"}) as connect:
            return self.finish(self.start(route)), connect

    def test_a_quota_moves_only_the_download(self):
        self.service.routes.save({"id": "wg-app", "kind": "wireguard", "tunnel": "system", "region": "Other"})
        self.adapters = [ADAPTER, {"name": "wg-app", "description": "WireGuard Tunnel", "status": "Up"}]
        task, _ = self.quota_on("direct")
        self.assertEqual(task.state, "completed", task.error)
        self.assertNotEqual(task.route_profile_id, "direct")
        self.assertEqual(self.service.store.get_setting("active_route_profile", "direct"), "direct")

    def test_a_quota_never_connects_or_moves_the_computers_vpn(self):
        task, connect = self.quota_on(VPN)
        connect.assert_not_called()
        self.assertEqual((task.state, task.route_profile_id), ("completed", "direct"), task.error)
        self.assertEqual(self.service.store.get_setting("active_route_profile", "direct"), "direct")

    def test_changing_the_address_of_one_download_leaves_the_rest(self):
        task = DownloadTask(self.url, self.root, state="needs_user", user_action="quota", route_profile_id=VPN)
        self.service.store.save(task)
        picked = {"route": {"id": "direct"}, "ip_changed": True}
        with mock.patch.object(self.service.vpn_orchestrator, "_rotate", return_value=picked) as rotate:
            result = self.service.dispatch("route_next_healthy", {"task_id": task.id})
        self.assertEqual(result["retried_task_id"], task.id)
        self.assertEqual(rotate.call_args.args[1], VPN)
        self.assertEqual((rotate.call_args.kwargs["activate"], rotate.call_args.kwargs["switch_system_vpn"]), (False, False))


if __name__ == "__main__":
    unittest.main()

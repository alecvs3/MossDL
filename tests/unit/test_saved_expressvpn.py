from unittest.mock import MagicMock, patch

import unittest

from engine.service import EngineService
from engine.vpn_providers import expressvpn


SMART = "sys-expressvpn-expressvpn-smart-canada-vancouver"
ONLINE = dict(logged_in=True, connected=True, region="Smart (canada-vancouver)")
OFFLINE = dict(logged_in=True, connected=False, regions=["canada-vancouver", "india-(via-uk)"])


def activate(service):
    return EngineService._dispatch_internal(service, "vpn_connect", {"profile_id": SMART})


class SavedExpressVpnTests(unittest.TestCase):
    def setUp(self):
        self.service = svc = MagicMock(spec=EngineService)
        svc._managed_by_rust = False
        svc._own_express_region = lambda: EngineService._own_express_region(svc)
        svc._remember_express_region = lambda region: EngineService._remember_express_region(svc, region)
        svc.store = MagicMock()
        svc.store.get_setting.return_value = SMART
        svc.routes = MagicMock()
        svc.routes.profiles.return_value = [dict(id=SMART, kind="system_vpn")]
        svc.routes.health.return_value = dict(healthy=True)
        svc.tunnels = MagicMock()
        svc.vpn_orchestrator = MagicMock()
        route = patch("engine.route_http.set_active_route")
        route.start()
        self.addCleanup(route.stop)

    def test_saved_smart_starts_and_stops_client(self):
        service = self.service
        with patch.object(expressvpn, "status", side_effect=[OFFLINE, ONLINE]), \
             patch.object(expressvpn, "connect", return_value=ONLINE) as start, \
             patch.object(expressvpn, "disconnect", return_value=OFFLINE) as stop:
            self.assertTrue(activate(service)["connected"])
            start.assert_called_once_with("smart")
            service.routes.health.assert_called_once_with(SMART, force=True, evpn_status=ONLINE)
            EngineService._dispatch_internal(service, "vpn_disconnect")
            stop.assert_called_once_with()

    def test_existing_smart_session_is_left_running(self):
        service = self.service
        with patch.object(expressvpn, "status", return_value=ONLINE), \
             patch.object(expressvpn, "connect") as start, patch.object(expressvpn, "disconnect") as stop:
            self.assertTrue(activate(service)["connected"])
            EngineService._dispatch_internal(service, "vpn_disconnect")
            start.assert_not_called()
            stop.assert_not_called()

    def test_saved_and_rotated_regions_use_cli_names(self):
        for slug, expected in [("expressvpn-canada-vancouver", "canada-vancouver"), ("india-via-uk", "india-(via-uk)")]:
            with self.subTest(slug=slug), patch.object(expressvpn, "status", return_value=OFFLINE), \
                 patch.object(expressvpn, "connect", return_value=dict(connected=True, region=expected)) as start:
                self.assertEqual(expressvpn.connect_saved("sys-expressvpn-" + slug), expected)
                start.assert_called_once_with(expected)

    def test_unconfirmed_connection_does_not_activate_route(self):
        service = self.service
        with patch.object(expressvpn, "status", return_value=OFFLINE), \
             patch.object(expressvpn, "connect", return_value=OFFLINE), self.assertRaisesRegex(RuntimeError, "confirm"):
            activate(service)
        service.store.set_setting.assert_not_called()
        service.routes.health.assert_not_called()

    def test_other_route_kinds_never_start_expressvpn(self):
        service = self.service
        service.routes.profiles.return_value = [dict(id=SMART, kind="wireguard")]
        service.routes.health.return_value = dict(healthy=False)
        with patch.object(expressvpn, "connect_saved") as start:
            self.assertFalse(activate(service)["connected"])
            start.assert_not_called()


class StateTests(unittest.TestCase):
    def state(self, out, rc=0):
        with patch.object(expressvpn, "find_cli", return_value="expressvpnctl"), patch.object(expressvpn, "_run", return_value=(rc, out, "")) as run:
            answer = expressvpn.state()
        run.assert_called_once()  # each call starts the CLI
        return answer

    def test_it_says_where_it_is_connected(self):
        self.assertEqual(self.state("Connected to usa-new-york\n\nNetwork Lock: enabled"),
                         {"installed": True, "logged_in": True, "connected": True, "region": "usa-new-york"})

    def test_off_and_not_answering(self):
        self.assertFalse(self.state("Disconnected\n\nLocation: Smart (canada-vancouver)\nSplit Tunnel: enabled")["connected"])
        self.assertEqual(self.state("service is not running", rc=1)["error"], "service is not running")

    def test_not_installed(self):
        with patch.object(expressvpn, "find_cli", return_value=None):
            self.assertFalse(expressvpn.state()["installed"])

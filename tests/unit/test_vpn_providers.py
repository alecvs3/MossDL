"""Unit tests for Tier A native VPN providers and tunnel config forwarding."""
from __future__ import annotations

import base64
import json
import unittest

from engine import wg_tunnels
from engine.vpn_providers import expressvpn, ipvanish, ivpn, nordvpn, pia, seed_providers, tor, warp


class VpnProvidersUnitTests(unittest.TestCase):
    def test_wg_config_for_forwards_psk_mtu_keepalive_and_reserved(self) -> None:
        secret = json.dumps({
            "provider": "warp",
            "private_key": "A" * 43 + "=",
            "preshared_key": "B" * 43 + "=",
            "addresses": ["172.16.0.2/32"],
            "dns": ["1.1.1.1"],
            "mtu": 1280,
            "persistent_keepalive": 20,
            "reserved": [12, 34, 56],
        })
        profile = {
            "id": "wg-warp-anycast",
            "endpoint": "162.159.192.1:2408",
            "peer_public_key": "C" * 43 + "=",
        }
        cfg = wg_tunnels.config_for(secret, profile)
        self.assertEqual(cfg["mtu"], 1280)
        self.assertEqual(cfg["dns"], ["1.1.1.1"])
        self.assertEqual(cfg["peer"]["preshared_key"], "B" * 43 + "=")
        self.assertEqual(cfg["peer"]["persistent_keepalive"], 20)
        self.assertEqual(cfg["peer"]["reserved"], [12, 34, 56])

    def test_warp_decode_reserved(self) -> None:
        b64 = base64.b64encode(bytes([0x0A, 0x1B, 0x2C])).decode("ascii")
        self.assertEqual(warp.decode_reserved(b64), [0x0A, 0x1B, 0x2C])
        self.assertIsNone(warp.decode_reserved(None))

    def test_ivpn_city_routes_uses_port_2049_and_lowest_load(self) -> None:
        sample = {
            "wireguard": [{
                "country_code": "SE",
                "country": "Sweden",
                "city": "Stockholm",
                "hosts": [
                    {"host": "198.51.100.10", "public_key": "pk-high", "load": 80},
                    {"host": "198.51.100.11", "public_key": "pk-low", "load": 15},
                ],
            }]
        }
        routes = ivpn.city_routes(sample, "secret://ivpn")
        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0]["id"], "wg-ivpn-se-stockholm")
        self.assertEqual(routes[0]["endpoint"], "198.51.100.11:2049")
        self.assertEqual(routes[0]["peer_public_key"], "pk-low")

    def test_nordvpn_city_routes_picks_lowest_load_online(self) -> None:
        servers = [
            {
                "status": "online",
                "station": "203.0.113.10",
                "load": 60,
                "locations": [{"country": {"name": "United States", "city": {"name": "New York"}}}],
                "technologies": [{"identifier": "wireguard_udp", "metadata": [{"name": "public_key", "value": "pk1"}]}],
            },
            {
                "status": "online",
                "station": "203.0.113.11",
                "load": 12,
                "locations": [{"country": {"name": "United States", "city": {"name": "New York"}}}],
                "technologies": [{"identifier": "wireguard_udp", "metadata": [{"name": "public_key", "value": "pk2"}]}],
            },
        ]
        routes = nordvpn.city_routes(servers, "secret://nord")
        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0]["endpoint"], "203.0.113.11:51820")
        self.assertEqual(routes[0]["peer_public_key"], "pk2")

    def test_pia_city_routes_stores_cn_and_skips_offline(self) -> None:
        sample = {
            "regions": [
                {"id": "us_nyc", "name": "US New York", "offline": False, "servers": {"wg": [{"ip": "198.51.100.20", "cn": "nyc401"}]}},
                {"id": "xx_off", "name": "Offline", "offline": True, "servers": {"wg": [{"ip": "198.51.100.21", "cn": "off1"}]}},
            ]
        }
        routes = pia.city_routes(sample, "secret://pia")
        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0]["id"], "wg-pia-us_nyc")
        self.assertEqual(routes[0]["endpoint"], "198.51.100.20:1337")
        self.assertEqual(routes[0]["peer_public_key"], "pia-cn:nyc401")

    def test_tor_isolation_credential_is_unique(self) -> None:
        c1 = tor.new_isolation_credential()
        c2 = tor.new_isolation_credential()
        self.assertNotEqual(c1, c2)
        self.assertIn(":", c1)

    def test_ipvanish_city_routes_picks_lowest_capacity(self) -> None:
        servers = [
            {"name": "nyc-a01.ipvanish.com", "ip_address": "198.51.100.5", "country": "United States", "city": "New York", "capacity": 70, "maintenance": False},
            {"name": "nyc-a02.ipvanish.com", "ip_address": "198.51.100.6", "country": "United States", "city": "New York", "capacity": 18, "maintenance": False},
            {"name": "nyc-a03.ipvanish.com", "ip_address": "198.51.100.7", "country": "United States", "city": "New York", "capacity": 5, "maintenance": True},
        ]
        routes = ipvanish.city_routes(servers, "secret://ipv")
        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0]["endpoint"], "198.51.100.6:51820")
        self.assertEqual(routes[0]["peer_public_key"], "ipv-host:nyc-a02.ipvanish.com")

    def test_expressvpn_status_parser(self) -> None:
        out = "Connected to usa-new-york\n\nProtocol in use: LightwayUdp\nNetwork Lock: enabled when connected\nSplit Tunnel: disabled\n"
        parsed = expressvpn._parse_status(out)
        self.assertTrue(parsed["logged_in"])
        self.assertTrue(parsed["connected"])
        self.assertEqual(parsed["region"], "usa-new-york")
        self.assertEqual(parsed["protocol"], "LightwayUdp")
        self.assertEqual(parsed["split_tunnel"], "disabled")

    def test_seed_provider_extracts_key_and_enforces_airvpn_psk(self) -> None:
        key = base64.b64encode(b"x" * 32).decode("ascii")
        conf_no_psk = f"[Interface]\nPrivateKey = {key}\nAddress = 10.128.0.2/16\n[Peer]\nPublicKey = {key}\nEndpoint = 1.2.3.4:1637\n"
        with self.assertRaises(ValueError):
            seed_providers.register_from_seed("airvpn", conf_no_psk)
        with self.assertRaises(ValueError):
            seed_providers.register_from_seed("windscribe", conf_no_psk)
        dev = seed_providers.register_from_seed("ovpn", conf_no_psk)
        self.assertEqual(dev["provider"], "ovpn")
        self.assertEqual(dev["private_key"], key)
        self.assertEqual(dev["mtu"], 1320)

    def test_ovpn_tier_a_register_and_cidr_normalization(self) -> None:
        from unittest.mock import patch
        from engine.vpn_providers import ovpn

        with patch.object(ovpn, "_form_request", return_value=(201, {
            "data": {"id": "k1", "key": "pub", "ipv4": "172.16.10.2", "ipv6": "fd00::2"}
        })):
            dev = ovpn.register({"username": "alice", "password": "secret"})
        self.assertEqual(dev["provider"], "ovpn")
        self.assertEqual(dev["addresses"], ["172.16.10.2/32", "fd00::2/128"])
        self.assertEqual(dev["mtu"], 1320)
        self.assertEqual(dev["dns"], ["46.227.67.134", "192.165.9.158"])

    def test_orchestrator_skips_same_ip_and_rotates_lru_without_pingpong(self) -> None:
        from engine.vpn_orchestrator import VpnRotationOrchestrator

        class _FakeStore:
            def __init__(self) -> None:
                self.settings = {"active_route_profile": "wg-mullvad-ca-van"}
            def get_setting(self, k: str, default=None):
                return self.settings.get(k, default)
            def set_setting(self, k: str, v):
                self.settings[k] = v

        class _FakeRoutes:
            def __init__(self) -> None:
                self._health_cache = {"wg-mullvad-ca-van": (0.0, {"healthy": True, "public_ip": "1.1.1.1"})}
                self._profiles = [
                    {"id": "wg-mullvad-ca-van", "kind": "wireguard", "region": "Canada · Vancouver", "enabled": True},
                    {"id": "wg-mullvad-ca-tor", "kind": "wireguard", "region": "Canada · Toronto", "enabled": True},
                    {"id": "wg-mullvad-us-nyc", "kind": "wireguard", "region": "USA · New York", "enabled": True},
                    {"id": "wg-mullvad-nl-ams", "kind": "wireguard", "region": "Netherlands · Amsterdam", "enabled": True},
                ]
                self._ips = {
                    "wg-mullvad-ca-van": "1.1.1.1",
                    "wg-mullvad-ca-tor": "1.1.1.1",  # same IP -> must be skipped!
                    "wg-mullvad-us-nyc": "2.2.2.2",
                    "wg-mullvad-nl-ams": "3.3.3.3",
                }
            def profiles(self):
                return list(self._profiles)
            def health(self, pid: str, force: bool = False):
                res = {"profile_id": pid, "healthy": True, "public_ip": self._ips[pid], "checked_at": 1.0}
                self._health_cache[pid] = (1.0, res)
                return res

        class _FakeService:
            def __init__(self) -> None:
                self.store = _FakeStore()
                self.routes = _FakeRoutes()
            def _sync_active_route(self) -> None:
                pass

        svc = _FakeService()
        orch = VpnRotationOrchestrator()
        r1 = orch.rotate(svc, current_id="wg-mullvad-ca-van")
        self.assertTrue(r1["ip_changed"])
        self.assertNotEqual(r1["new_ip"], "1.1.1.1")
        # Second click must NOT ping-pong back to ca-van or same IP; must pick the remaining distinct server!
        r2 = orch.rotate(svc, current_id=r1["route"]["id"])
        self.assertTrue(r2["ip_changed"])
        self.assertNotIn(r2["new_ip"], {"1.1.1.1", r1["new_ip"]})


if __name__ == "__main__":
    unittest.main()

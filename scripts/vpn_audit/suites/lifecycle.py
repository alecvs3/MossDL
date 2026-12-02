"""Tier 1: Failover cascade, telemetry completeness, secret lifecycle, and Mullvad control-plane."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
from typing import Any

from engine import mullvad, route_http
from engine.telemetry import telemetry_bus
from engine.wireguard_conf import parse_wireguard_conf

from ..lab.canaries import LocalTargetServer
from ..lab.local_proxies import LocalHttpProxy
from ..lab.wg_pool import IsolatedService, WgTestPeer, binaries_available
from ..runner import AuditFinding, make_finding, run_check


class _MockMullvadApi:
    """Minimal local Mullvad API server for account register/relays/unregister testing."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, code: int, body: dict[str, Any] | None) -> None:
                raw = json.dumps(body).encode() if body is not None else b""
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                if raw:
                    self.wfile.write(raw)

            def do_POST(self) -> None:
                parent.calls.append(("POST", self.path))
                if self.path == "/auth/v1/token":
                    self._send(200, {"access_token": "tok-audit"})
                elif self.path == "/accounts/v1/devices":
                    self._send(201, {
                        "id": "dev-1", "name": "audit-box",
                        "ipv4_address": "10.64.1.2/32", "ipv6_address": "fc00::2/128",
                    })
                else:
                    self._send(404, {"error": "not found"})

            def do_GET(self) -> None:
                parent.calls.append(("GET", self.path))
                if self.path == "/public/relays/wireguard/v2":
                    self._send(200, {
                        "locations": {"se-sto": {"country": "Sweden", "city": "Stockholm"},
                                      "us-nyc": {"country": "USA", "city": "New York"}},
                        "wireguard": {"relays": [
                            {"active": True, "location": "se-sto", "public_key": "A" * 43 + "=",
                             "ipv4_addr_in": "193.138.218.71", "weight": 100},
                            {"active": True, "location": "us-nyc", "public_key": "B" * 43 + "=",
                             "ipv4_addr_in": "198.51.100.10", "weight": 100},
                        ]},
                    })
                else:
                    self._send(404, {"error": "not found"})

            def do_DELETE(self) -> None:
                parent.calls.append(("DELETE", self.path))
                self._send(204, None)

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._srv.server_address[1]}"
        threading.Thread(target=self._srv.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._srv.shutdown()
        self._srv.server_close()

    def __enter__(self) -> "_MockMullvadApi":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


def run_suite(*, repro: str | None = None, live_config: str | None = None) -> list[AuditFinding]:
    suite = "lifecycle"
    findings: list[AuditFinding] = []

    # 1. Failover cascade priority + structured telemetry on every skipped candidate
    cid = f"{suite}.failover_priority_and_telemetry"
    if not repro or repro == cid:
        def _failover():
            with LocalTargetServer() as target, LocalHttpProxy() as good_px, IsolatedService() as iso:
                from engine.models import DownloadTask
                svc = iso.service
                svc.store.save(DownloadTask(id="task-1", source_url=f"{target.base_url}/small", destination="."))
                svc.dispatch("route_save", {"id": "dead-socks", "kind": "socks5", "endpoint": "socks5://127.0.0.1:1"})
                svc.dispatch("route_save", {"id": "good-http", "kind": "http_proxy", "endpoint": good_px.endpoint,
                                            "healthcheck_url": f"{target.base_url}/ip"})
                svc.dispatch("route_save", {"id": "direct", "kind": "direct",
                                            "healthcheck_url": f"{target.base_url}/ip"})

                # Capture telemetry events
                events: list[dict[str, Any]] = []
                orig_record = telemetry_bus.record

                def _cap(*args: Any, **kwargs: Any) -> Any:
                    events.append(kwargs)
                    return orig_record(*args, **kwargs)

                telemetry_bus.record = _cap  # type: ignore[method-assign]
                try:
                    # With include_proxies=True, dead-socks is skipped (unhealthy) and good-http wins over direct
                    nxt = svc.routes.next_healthy_route("task-1", include_proxies=True, allow_direct=True)
                    assert nxt is not None and nxt.id == "good-http", f"Expected good-http, got {nxt}"
                    # Mark good-http failed for task-1 -> must fall back to direct
                    svc.routes.record_attempt("task-1", "good-http", "failed", "503")
                    nxt2 = svc.routes.next_healthy_route("task-1", include_proxies=True, allow_direct=True)
                    assert nxt2 is not None and nxt2.id == "direct", f"Expected direct fallback, got {nxt2}"
                    # With allow_direct=False -> must return None (fail-closed)
                    nxt3 = svc.routes.next_healthy_route("task-1", include_proxies=True, allow_direct=False)
                    assert nxt3 is None, f"Expected None when allow_direct=False, got {nxt3}"
                finally:
                    telemetry_bus.record = orig_record  # type: ignore[method-assign]

                reasons = {e.get("context", {}).get("reason") for e in events if e.get("subsystem") == "engine:routes"}
                for expected_reason in ("unhealthy", "already_failed_for_task", "direct_fallback_disabled_by_setting"):
                    assert expected_reason in reasons, f"Missing telemetry skip reason {expected_reason!r}; got {reasons}"

        findings.append(run_check(cid, suite, 1, _failover, severity="HIGH",
                                  permutation={"pool": ["dead-socks", "good-http", "direct"]}))

    # 2. Secret lifecycle: overwrite cleanup & shared device-key preservation on single-city delete
    cid = f"{suite}.secret_shared_device_key_safety"
    if not repro or repro == cid:
        def _secrets():
            if not binaries_available():
                return ("SKIP", "wg-test-peer not built", "")
            with WgTestPeer() as peer, IsolatedService() as iso:
                svc = iso.service
                # Standalone .conf overwrite rotates the stored secret in place
                s1 = svc.dispatch("route_save_wireguard", {"id": "wg-solo", "conf_text": peer.conf})
                ref1 = s1["credential_ref"]
                conf2 = peer.conf + "\n# rotated-marker\n"
                s2 = svc.dispatch("route_save_wireguard", {"id": "wg-solo", "conf_text": conf2})
                ref2 = s2["credential_ref"]
                resolved = svc.secrets.resolve_operation(ref2)
                assert resolved and "# rotated-marker" in resolved, "Rotated WireGuard secret was not updated"
                if ref1 != ref2:
                    assert svc.secrets.resolve_operation(ref1) is None, "Old secret leaked after overwrite"

                # Shared account device key across 2 cities: deleting 1 city must preserve key; deleting 2nd removes it
                parsed = parse_wireguard_conf(peer.conf)
                shared_ref = svc.secrets.put(json.dumps({"private_key": parsed["interface"]["PrivateKey"],
                                                         "addresses": ["10.0.0.2/32"]}), kind="wireguard_device")
                for city in ("wg-mullvad-se-sto", "wg-mullvad-us-nyc"):
                    svc.dispatch("route_save", {"id": city, "kind": "wireguard", "tunnel": "core",
                                                "credential_ref": shared_ref, "endpoint": parsed["endpoint"],
                                                "peer_public_key": parsed["peer"]["PublicKey"]})
                svc.dispatch("route_delete", {"profile_id": "wg-mullvad-se-sto"})
                assert svc.secrets.resolve_operation(shared_ref) is not None, \
                    "Deleting one Mullvad city wiped the shared device key still needed by other cities!"
                svc.dispatch("route_delete", {"profile_id": "wg-mullvad-us-nyc"})
                assert svc.secrets.resolve_operation(shared_ref) is None, \
                    "Deleting the last route referencing shared_ref did not clean up the secret!"

        findings.append(run_check(cid, suite, 1, _secrets, severity="HIGH",
                                  permutation={"op": "overwrite + shared_ref_delete"}))

    # 3. Mullvad control-plane sign-out while active route is broken/connecting
    cid = f"{suite}.mullvad_signout_under_broken_active_route"
    if not repro or repro == cid:
        def _mullvad_deadlock():
            with _MockMullvadApi() as api, IsolatedService() as iso:
                svc = iso.service
                orig_api = mullvad.API
                mullvad.API = api.url
                try:
                    reg = svc.dispatch("provider_account_login", {"provider": "mullvad", "account_number": "1234567812345678"})
                    assert reg.get("locations", 0) == 2 or len(reg.get("routes", [])) == 2
                    # Simulate active route currently broken/connecting (e.g. revoked device key)
                    route_http.set_active_route("wg-mullvad-se-sto", None, error="connecting the WireGuard tunnel")
                    # User tries to disconnect/unregister their Mullvad account to recover!
                    svc.dispatch("provider_account_logout", {"provider": "mullvad"})
                    assert any(m == "DELETE" for m, _ in api.calls), "Mullvad unregister was never sent"
                finally:
                    mullvad.API = orig_api
                    route_http.set_active_route("direct", None)

        findings.append(run_check(cid, suite, 1, _mullvad_deadlock, severity="HIGH",
                                  permutation={"active_route": "broken_wg", "op": "vpn_account_disconnect"}))

    return findings

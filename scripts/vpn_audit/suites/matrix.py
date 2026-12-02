"""Tier 1: Route x Client x Operation real-socket permutation matrix."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from engine import route_http
from engine.models import ResolvedItem
from engine.rust_backend import RustTransferBackend
from engine.wireguard_conf import parse_wireguard_conf

from ..lab.canaries import LocalTargetServer, dns_leak_trap, poisoned_env_proxies
from ..lab.local_proxies import LocalHttpProxy, LocalSocks5Proxy
from ..lab.wg_pool import IsolatedService, WgTestPeer, binaries_available
from ..runner import AuditFinding, make_finding, run_check


def run_suite(*, repro: str | None = None, live_config: str | None = None) -> list[AuditFinding]:
    suite = "matrix"
    findings: list[AuditFinding] = []
    if not binaries_available():
        findings.append(make_finding(f"{suite}.skip", suite, 1, "SKIP", severity="INFO",
                                     summary="transfer-core or wg-test-peer not built"))
        return findings

    with (
        LocalTargetServer(ip_label="203.0.113.10") as target,
        LocalHttpProxy() as http_open,
        LocalHttpProxy(auth=("alice", "p@ss:word#1")) as http_auth,
        LocalSocks5Proxy(virtual_hosts={"canary.internal": "127.0.0.1"}) as socks_open,
        LocalSocks5Proxy(auth=("bob", "s:e%c#ret"), virtual_hosts={"canary.internal": "127.0.0.1"}) as socks_auth,
        WgTestPeer() as wg_peer,
        IsolatedService() as iso,
    ):
        svc = iso.service
        auth_http_ref = svc.secrets.put("alice:p@ss:word#1", kind="proxy_credentials")
        auth_socks_ref = svc.secrets.put("bob:s:e%c#ret", kind="proxy_credentials")

        svc.dispatch("route_save", {"id": "http-open", "kind": "http_proxy", "endpoint": http_open.endpoint,
                                    "healthcheck_url": f"{target.base_url}/ip"})
        svc.dispatch("route_save", {"id": "http-auth", "kind": "http_proxy", "endpoint": http_auth.endpoint,
                                    "credential_ref": auth_http_ref, "healthcheck_url": f"{target.base_url}/ip"})
        svc.dispatch("route_save", {"id": "socks-open", "kind": "socks5", "endpoint": socks_open.endpoint,
                                    "healthcheck_url": f"http://canary.internal:{target.port}/ip"})
        svc.dispatch("route_save", {"id": "socks-auth", "kind": "socks5", "endpoint": socks_auth.endpoint,
                                    "credential_ref": auth_socks_ref,
                                    "healthcheck_url": f"http://canary.internal:{target.port}/ip"})
        svc.dispatch("route_save_wireguard", {"id": "wg-conf", "region": "Loop", "conf_text": wg_peer.conf})

        parsed = parse_wireguard_conf(wg_peer.conf)
        dev_ref = svc.secrets.put(json.dumps({
            "private_key": parsed["interface"]["PrivateKey"],
            "addresses": ["10.0.0.2/32"],
            "dns": ["10.0.0.1"],
        }), kind="wireguard_device")
        svc.dispatch("route_save", {
            "id": "wg-device", "kind": "wireguard", "tunnel": "core",
            "credential_ref": dev_ref, "endpoint": parsed["endpoint"],
            "peer_public_key": parsed["peer"]["PublicKey"],
        })

        # 1. Direct route ignores poisoned HTTP_PROXY env vars
        cid = f"{suite}.direct_env_poison_immune"
        if not repro or repro == cid:
            def _direct_env():
                iso.activate("direct")
                with poisoned_env_proxies():
                    with route_http.urlopen(f"{target.base_url}/small", timeout=5.0) as r:
                        assert r.read() == b"ok-audit"
            findings.append(run_check(cid, suite, 1, _direct_env, severity="CRITICAL",
                                      permutation={"route": "direct", "env_proxy": "poisoned"}))

        # 2. HTTP proxy (open & auth) via route_http + RustTransferBackend
        for rid, px in (("http-open", http_open), ("http-auth", http_auth)):
            cid = f"{suite}.{rid}_urlopen"
            if not repro or repro == cid:
                def _u(r=rid, proxy_srv=px):
                    before = len(proxy_srv.requests)
                    iso.activate(r)
                    with route_http.urlopen(f"{target.base_url}/small", timeout=5.0) as resp:
                        assert resp.read() == b"ok-audit"
                    assert len(proxy_srv.requests) > before, f"request bypassed {r}"
                findings.append(run_check(cid, suite, 1, _u, severity="CRITICAL",
                                          permutation={"route": rid, "client": "route_http.urlopen"}))

            cid_h = f"{suite}.{rid}_health"
            if not repro or repro == cid_h:
                def _h(r=rid):
                    res = svc.routes.health(r, force=True)
                    assert res.get("healthy"), f"health failed for {r}: {res.get('error')}"
                findings.append(run_check(cid_h, suite, 1, _h, severity="HIGH",
                                          permutation={"route": rid, "client": "routes.health"}))

        # 3. SOCKS5 (open & auth) remote-DNS enforcement (canary.internal MUST NOT hit local DNS)
        for rid, spx in (("socks-open", socks_open), ("socks-auth", socks_auth)):
            cid = f"{suite}.{rid}_remote_dns"
            if not repro or repro == cid:
                def _s(r=rid, proxy_srv=spx):
                    iso.activate(r)
                    with dns_leak_trap({"canary.internal"}) as leaked:
                        with route_http.urlopen(f"http://canary.internal:{target.port}/small", timeout=5.0) as resp:
                            assert resp.read() == b"ok-audit"
                        assert not leaked, f"DNS leaked locally for {r}: {leaked}"
                    assert any(c["atyp"] == "domain" and c["host"] == "canary.internal" for c in proxy_srv.connections), \
                        f"SOCKS5 did not receive remote domain ATYP=0x03 for {r}"
                findings.append(run_check(cid, suite, 1, _s, severity="CRITICAL",
                                          permutation={"route": rid, "client": "route_http.urlopen", "op": "remote_dns"}))

            cid_h = f"{suite}.{rid}_health_dns_and_auth"
            if not repro or repro == cid_h:
                def _sh(r=rid):
                    with dns_leak_trap({"canary.internal"}) as leaked:
                        res = svc.routes.health(r, force=True)
                    assert not leaked, f"routes.health() leaked DNS locally for {r}: {leaked}"
                    assert res.get("healthy"), f"routes.health() failed for {r}: {res.get('error')}"
                findings.append(run_check(cid_h, suite, 1, _sh, severity="HIGH",
                                          permutation={"route": rid, "client": "routes.health", "op": "remote_dns+auth"}))

        # 4. WireGuard (.conf & device-key) via route_http + RustTransferBackend segmented transfer + no secret leak
        for rid in ("wg-conf", "wg-device"):
            cid = f"{suite}.{rid}_e2e_and_segmented"
            if not repro or repro == cid:
                def _wg(r=rid):
                    iso.activate(r)
                    iso.wait_connected(timeout=15.0)
                    with dns_leak_trap({"test.internal"}) as leaked, poisoned_env_proxies():
                        with route_http.urlopen("http://test.internal/small", timeout=10.0) as resp:
                            assert resp.read() == b"hello"
                        assert not leaked, f"DNS leaked locally for {r}: {leaked}"
                    with TemporaryDirectory() as dl_dir:
                        item = ResolvedItem("generic", "http://test.internal/bulk", "bulk.bin",
                                            size=32 * 1024 * 1024, direct_url="http://test.internal/bulk")
                        out = RustTransferBackend(min_segment_size=4 * 1024 * 1024).download(
                            item, dl_dir, route_profile=svc._usable_route_profile(r))
                        assert Path(out).stat().st_size == 32 * 1024 * 1024
                    # Ensure route_list never exposes PrivateKey or raw secret
                    dumped = json.dumps(svc.dispatch("route_list", {}))
                    assert parsed["interface"]["PrivateKey"] not in dumped, "PrivateKey leaked in route_list"
                findings.append(run_check(cid, suite, 1, _wg, severity="CRITICAL",
                                          permutation={"route": rid, "client": "urlopen+rust_segmented"}))

        iso.activate("direct")
    return findings

"""Tier 1: Concurrency, route-flapping races, HoL lock contention, and task-route isolation."""
from __future__ import annotations

import asyncio
import threading
import time

from engine import route_http
from engine.wireguard_conf import parse_wireguard_conf

from ..lab.canaries import LocalTargetServer
from ..lab.local_proxies import LocalHttpProxy
from ..lab.udp_fault_proxy import UdpFaultProxy
from ..lab.wg_pool import IsolatedService, WgTestPeer, binaries_available
from ..runner import AuditFinding, make_finding, run_check


def run_suite(*, repro: str | None = None, live_config: str | None = None) -> list[AuditFinding]:
    suite = "races"
    findings: list[AuditFinding] = []
    if not binaries_available():
        findings.append(make_finding(f"{suite}.skip", suite, 1, "SKIP", severity="INFO",
                                     summary="transfer-core or wg-test-peer not built"))
        return findings

    # 1. Rapid route flapping: wg-slow -> direct (does slow connect clobber direct?)
    cid = f"{suite}.rapid_flap_stale_connect_clobber"
    if not repro or repro == cid:
        def _flap():
            with WgTestPeer() as peer, IsolatedService() as iso:
                ep_host, ep_port_s = parse_wireguard_conf(peer.conf)["endpoint"].rsplit(":", 1)
                with UdpFaultProxy(ep_host, int(ep_port_s), delay_ms=400.0) as slow_udp:
                    svc = iso.service
                    svc.dispatch("route_save_wireguard", {
                        "id": "wg-slow", "region": "Slow", "conf_text": slow_udp.rewrite_conf(peer.conf),
                    })
                    # Activate slow WG tunnel, then immediately switch back to direct before handshake finishes
                    iso.activate("wg-slow")
                    time.sleep(0.05)
                    iso.activate("direct")
                    # Wait long enough for the stale background _connect_active_tunnel thread to finish
                    time.sleep(1.5)
                    active_id = route_http._active.profile_id
                    active_px = route_http._active.proxy
                    assert active_id == "direct" and active_px is None, (
                        f"Stale tunnel-connect thread clobbered active route! "
                        f"Expected direct/None, got {active_id!r}/{active_px!r}"
                    )
                    # Also verify no orphan tunnel was left running
                    st = svc.dispatch("tunnel_status", {})
                    assert "wg-slow" not in st, f"Orphan tunnel left running after switching to direct: {st}"

        findings.append(run_check(cid, suite, 1, _flap, severity="HIGH",
                                  permutation={"sequence": "wg-slow -> (50ms) -> direct"}))

    # 2. Head-of-Line blocking: unreachable blackhole peer vs concurrent healthy peer + tunnel_status
    cid = f"{suite}.hol_lock_blackhole_blocks_healthy"
    if not repro or repro == cid:
        def _hol():
            with WgTestPeer() as good_peer, IsolatedService() as iso:
                ep_host, ep_port_s = parse_wireguard_conf(good_peer.conf)["endpoint"].rsplit(":", 1)
                with UdpFaultProxy(ep_host, int(ep_port_s), blackhole=True) as blackhole:
                    svc = iso.service
                    svc.dispatch("route_save_wireguard", {
                        "id": "wg-dead", "region": "Dead", "conf_text": blackhole.rewrite_conf(good_peer.conf),
                    })
                    svc.dispatch("route_save_wireguard", {
                        "id": "wg-good", "region": "Good", "conf_text": good_peer.conf,
                    })
                    dead_prof = next(p for p in svc.routes.profiles() if p["id"] == "wg-dead")
                    good_prof = next(p for p in svc.routes.profiles() if p["id"] == "wg-good")

                    dead_err: list[str] = []

                    def _start_dead():
                        try:
                            svc.tunnels.ensure(dead_prof)
                        except Exception as exc:
                            dead_err.append(str(exc))

                    t_dead = threading.Thread(target=_start_dead, daemon=True)
                    t_dead.start()
                    time.sleep(0.25)  # let wg-dead enter handshake wait

                    t0 = time.perf_counter()
                    socks_good = svc.tunnels.ensure(good_prof)
                    good_elapsed = time.perf_counter() - t0
                    t_dead.join(timeout=15.0)

                    assert socks_good, "healthy tunnel failed to start"
                    assert good_elapsed < 3.0, (
                        f"Head-of-line blocking detected: healthy tunnel took {good_elapsed:.2f}s "
                        f"because blackhole tunnel held the lock during 10s handshake wait"
                    )

        findings.append(run_check(cid, suite, 1, _hol, severity="HIGH",
                                  permutation={"concurrent": ["wg-blackhole", "wg-good"]}))

    # 3. ContextVar bind_task_route isolation across 16 concurrent asyncio tasks + to_thread
    cid = f"{suite}.task_route_contextvar_isolation"
    if not repro or repro == cid:
        def _ctx_iso():
            with LocalTargetServer() as target, LocalHttpProxy() as px_a, LocalHttpProxy() as px_b:
                async def _run() -> None:
                    route_http.set_active_route("direct", None)

                    async def _worker(idx: int) -> None:
                        my_proxy = px_a.endpoint if idx % 2 == 0 else px_b.endpoint
                        route_http.bind_task_route(my_proxy)
                        for _ in range(4):
                            # Mutate global route mid-flight to try to poison tasks
                            route_http.set_active_route("poison", None, error="global broken")
                            got = await asyncio.to_thread(route_http.active_proxy)
                            assert got == my_proxy, f"task {idx} saw {got!r}, expected {my_proxy!r}"
                            await asyncio.sleep(0.005)
                            def _fetch() -> bytes:
                                with route_http.urlopen(f"{target.base_url}/small", timeout=5.0) as r:
                                    return r.read()
                            body = await asyncio.to_thread(_fetch)
                            assert body == b"ok-audit"

                    await asyncio.gather(*(_worker(i) for i in range(16)))
                    route_http.set_active_route("direct", None)

                asyncio.run(_run())
                assert len(px_a.requests) >= 32 and len(px_b.requests) >= 32, (
                    f"Expected >=32 hits on each proxy, got A={len(px_a.requests)} B={len(px_b.requests)}"
                )

        findings.append(run_check(cid, suite, 1, _ctx_iso, severity="CRITICAL",
                                  permutation={"tasks": 16, "hops": "asyncio.to_thread"}))

    return findings

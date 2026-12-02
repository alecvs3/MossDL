"""Tier 1: Rust userspace WireGuard stack torture (DNS burst, SOCKS5 fuzz, crash recovery)."""
from __future__ import annotations

import socket
import time
from concurrent.futures import ThreadPoolExecutor

from engine import route_http, rust_session

from ..lab.wg_pool import IsolatedService, WgTestPeer, binaries_available
from ..runner import AuditFinding, make_finding, run_check


def run_suite(*, repro: str | None = None, live_config: str | None = None) -> list[AuditFinding]:
    suite = "stack"
    findings: list[AuditFinding] = []
    if not binaries_available():
        findings.append(make_finding(f"{suite}.skip", suite, 1, "SKIP", severity="INFO",
                                     summary="transfer-core or wg-test-peer not built"))
        return findings

    with WgTestPeer() as peer, IsolatedService() as iso:
        svc = iso.service
        svc.dispatch("route_save_wireguard", {"id": "wg-stack", "region": "Stack", "conf_text": peer.conf})
        iso.activate("wg-stack")
        socks_url = iso.wait_connected(timeout=15.0)
        assert socks_url is not None
        socks_host, socks_port_s = socks_url.replace("socks5h://", "").rsplit(":", 1)
        socks_port = int(socks_port_s)

        # 1. SOCKS5 malformed protocol fuzzing (must never crash tunnel or hang)
        cid = f"{suite}.socks5_protocol_fuzz"
        if not repro or repro == cid:
            def _socks_fuzz():
                payloads = [
                    b"\x04\x01\x00\x50\x7f\x00\x00\x01\x00",  # SOCKS4 wrong version
                    b"\x05\x01\x02",                          # only user/pass auth (unsupported)
                    b"\x05\x01\x00\x05\x02\x00\x01\x0a\x00\x00\x01\x00\x50",  # BIND command (0x02)
                    b"\x05\x01\x00\x05\x01\x00\x09\x00\x00",  # invalid ATYP 0x09
                    b"\x05\x01\x00\x05\x01\x00\x03\x02\xff\xfe\x00\x50",  # invalid UTF-8 domain
                    b"\x05",                                  # truncated greeting EOF
                ]
                for raw in payloads:
                    with socket.create_connection((socks_host, socks_port), timeout=3.0) as s:
                        s.settimeout(1.0)
                        s.sendall(raw)
                        try:
                            s.recv(64)
                        except (socket.timeout, ConnectionResetError, BrokenPipeError, OSError):
                            pass
                # Tunnel must still be completely healthy after fuzzing
                with route_http.urlopen("http://test.internal/small", timeout=8.0) as r:
                    assert r.read() == b"hello"

            findings.append(run_check(cid, suite, 1, _socks_fuzz, severity="HIGH",
                                      permutation={"fuzz_packets": 6}))

        # 2. 32-way concurrent DNS burst (exceeds 16-slot smoltcp DNS socket table)
        cid = f"{suite}.dns_32_slot_burst"
        if not repro or repro == cid:
            def _dns_burst():
                def _hit(i: int) -> str:
                    host = "test.internal" if i % 4 == 0 else f"nx-{i}.invalid"
                    try:
                        with route_http.urlopen(f"http://{host}/small", timeout=8.0) as r:
                            return "ok" if r.read() == b"hello" else "bad"
                    except Exception:
                        return "err"

                with ThreadPoolExecutor(max_workers=32) as pool:
                    results = list(pool.map(_hit, range(32)))

                # Every valid test.internal request (8 of them) must succeed, not fail from DNS slot exhaustion
                valid_results = [results[i] for i in range(0, 32, 4)]
                ok_count = sum(1 for r in valid_results if r == "ok")
                assert ok_count == len(valid_results), (
                    f"DNS burst caused valid lookups to fail: {ok_count}/{len(valid_results)} succeeded "
                    f"(smoltcp 16-slot DNS table saturation)"
                )

            findings.append(run_check(cid, suite, 1, _dns_burst, severity="MEDIUM",
                                      permutation={"concurrent_dns": 32, "smoltcp_slots": 16}))

        # 3. Abrupt mid-stream client disconnect during /bulk (must not wedge tunnel)
        cid = f"{suite}.abrupt_disconnect_bulk_recovery"
        if not repro or repro == cid:
            def _abrupt():
                for _ in range(4):
                    with route_http.urlopen("http://test.internal/bulk", timeout=8.0) as r:
                        chunk = r.read(65536)
                        assert len(chunk) == 65536
                # Tunnel must remain responsive after 4 abrupt mid-body closes
                with route_http.urlopen("http://test.internal/small", timeout=8.0) as r:
                    assert r.read() == b"hello"

            findings.append(run_check(cid, suite, 1, _abrupt, severity="HIGH",
                                      permutation={"abrupt_closes": 4}))

        # 4. Core process crash & generation recovery
        cid = f"{suite}.core_crash_generation_recovery"
        if not repro or repro == cid:
            def _crash():
                sess = rust_session.session()
                old_gen = sess.generation
                # Kill transfer-core subprocess abruptly
                proc = getattr(sess, "_process", None)
                assert proc is not None, "transfer-core process handle not found on session"
                proc.kill()
                proc.wait(timeout=5)
                # Ensure tunnel recovers cleanly on a new generation
                prof = next(p for p in svc.routes.profiles() if p["id"] == "wg-stack")
                new_socks = svc.tunnels.ensure(prof)
                assert rust_session.session().generation > old_gen, "session generation did not advance"
                with route_http.urlopen("http://test.internal/small", timeout=10.0,
                                        proxy=f"socks5h://{new_socks}") as r:
                    assert r.read() == b"hello"

            findings.append(run_check(cid, suite, 1, _crash, severity="HIGH",
                                      permutation={"fault": "SIGKILL transfer-core"}))

        iso.activate("direct")
    return findings

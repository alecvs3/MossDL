"""Tier 0: RouteManager validation, credentials, proxy_url_for, and adapter matching fuzzer."""
from __future__ import annotations

import itertools
from typing import Any

from engine import route_http
from engine.routes import RouteManager, SUPPORTED_KINDS, with_proxy_credentials

from .runner import AuditFinding, run_check


def run_suite(*, repro: str | None = None, live_config: str | None = None) -> list[AuditFinding]:
    suite = "fuzz_routes"
    findings: list[AuditFinding] = []

    # 1. Credential injection with special characters & IPv6 literals
    cred_cases = [
        ("basic", "http://127.0.0.1:8080", "alice:secret", "http://alice:secret@127.0.0.1:8080"),
        ("special_chars", "socks5://127.0.0.1:1080", "u@name:p:a/s%s#1", "socks5://u%40name:p%3Aa%2Fs%25s%231@127.0.0.1:1080"),
        ("ipv6_host", "http://[::1]:8080", "user:pass", "http://user:pass@[::1]:8080"),
        ("colon_in_pass", "socks5://proxy.local:1080", "usr:pa:ss:word", "socks5://usr:pa%3Ass%3Aword@proxy.local:1080"),
        ("empty_secret", "http://127.0.0.1:8080", None, "http://127.0.0.1:8080"),
    ]
    for name, ep, secret, expected in cred_cases:
        cid = f"{suite}.cred_{name}"
        if repro and repro != cid:
            continue

        def _chk(e=ep, s=secret, exp=expected):
            got = with_proxy_credentials(e, s)
            assert got == exp, f"got {got!r}, expected {exp!r}"

        findings.append(run_check(cid, suite, 0, _chk, severity="MEDIUM",
                                  permutation={"endpoint": ep, "secret_shape": name}))

    # 2. RouteManager.validate matrix across kinds x tunnel x endpoint shapes
    val_cases: list[tuple[str, dict[str, Any], bool]] = [
        ("direct_ok", {"id": "direct", "kind": "direct"}, True),
        ("empty_id", {"id": "   ", "kind": "direct"}, False),
        ("bad_kind", {"id": "x", "kind": "openvpn"}, False),
        ("http_proxy_ok", {"id": "p1", "kind": "http_proxy", "endpoint": "http://127.0.0.1:8080"}, True),
        ("http_proxy_embedded_creds", {"id": "p2", "kind": "http_proxy", "endpoint": "http://u:p@127.0.0.1:8080"}, False),
        ("http_proxy_wrong_scheme", {"id": "p3", "kind": "http_proxy", "endpoint": "socks5://127.0.0.1:8080"}, False),
        ("socks5_ok", {"id": "s1", "kind": "socks5", "endpoint": "socks5://127.0.0.1:1080"}, True),
        ("socks5_no_port", {"id": "s2", "kind": "socks5", "endpoint": "socks5://127.0.0.1"}, False),
        ("wg_core_ok", {"id": "wg-1", "kind": "wireguard", "tunnel": "core", "endpoint": "1.2.3.4:51820"}, True),
        ("wg_system_ok", {"id": "wg-2", "kind": "wireguard", "tunnel": "system"}, True),
        ("wg_bad_tunnel", {"id": "wg-3", "kind": "wireguard", "tunnel": "docker"}, False),
        ("proxy_with_tunnel", {"id": "p4", "kind": "http_proxy", "endpoint": "http://127.0.0.1:8080", "tunnel": "core"}, False),
    ]
    for name, prof, ok in val_cases:
        cid = f"{suite}.validate_{name}"
        if repro and repro != cid:
            continue

        def _chk(p=prof, expect_ok=ok):
            try:
                RouteManager.validate(p)
                if not expect_ok:
                    return ("FAIL", f"Expected ValueError for {p}", "")
            except ValueError as exc:
                if expect_ok:
                    return ("FAIL", f"Unexpected ValueError: {exc}", "")

        findings.append(run_check(cid, suite, 0, _chk, severity="MEDIUM", permutation=prof))

    # 3. route_http.proxy_url_for + playwright_proxy remote-DNS & auth enforcement
    proxy_url_cases = [
        ("wg_core_socks5h", {"kind": "wireguard", "local_proxy": "127.0.0.1:5555"}, "socks5h://127.0.0.1:5555"),
        ("wg_system_kernel", {"kind": "wireguard"}, None),
        ("socks5_upgrades_to_5h", {"kind": "socks5", "endpoint": "socks5://127.0.0.1:1080"}, "socks5h://127.0.0.1:1080"),
        ("docker_socks5_5h", {"kind": "docker_socks5", "endpoint": "socks5://127.0.0.1:1080"}, "socks5h://127.0.0.1:1080"),
        ("http_proxy_kept", {"kind": "http_proxy", "endpoint": "http://127.0.0.1:8080"}, "http://127.0.0.1:8080"),
    ]
    for name, prof, expected in proxy_url_cases:
        cid = f"{suite}.proxy_url_{name}"
        if repro and repro != cid:
            continue

        def _chk(p=prof, exp=expected):
            got = route_http.proxy_url_for(p)
            assert got == exp, f"got {got!r}, expected {exp!r}"

        findings.append(run_check(cid, suite, 0, _chk, severity="CRITICAL", permutation=prof))

    # 4. Playwright SOCKS auth fail-closed check
    cid = f"{suite}.playwright_socks_auth_refused"
    if not repro or repro == cid:
        def _chk_pw():
            try:
                route_http.playwright_proxy("socks5h://user:pass@127.0.0.1:1080")
                return ("FAIL", "Playwright allowed authenticated SOCKS5 (Chromium silently drops auth or fails open)", "")
            except route_http.RouteUnavailable:
                return ("PASS", "ok", "")

        findings.append(run_check(cid, suite, 0, _chk_pw, severity="CRITICAL"))

    # 5. All SUPPORTED_KINDS covered
    cid = f"{suite}.supported_kinds_exhaustive"
    if not repro or repro == cid:
        def _chk_kinds():
            for kind in sorted(SUPPORTED_KINDS):
                if kind in {"http_proxy", "socks5", "docker_socks5"}:
                    try:
                        route_http.proxy_url_for({"kind": kind, "endpoint": ""})
                        return ("FAIL", f"Kind {kind!r} with empty endpoint did not raise RouteUnavailable", "")
                    except route_http.RouteUnavailable:
                        pass
                else:
                    assert route_http.proxy_url_for({"kind": kind}) is None

        findings.append(run_check(cid, suite, 0, _chk_kinds, severity="HIGH"))

    return findings

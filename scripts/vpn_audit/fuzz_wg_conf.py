"""Tier 0: WireGuard .conf permutation fuzzer & Python <-> Rust parity audit."""
from __future__ import annotations

import base64
import time
from typing import Any

from engine.wg_tunnels import core_config
from engine.wireguard_conf import parse_wireguard_conf

from .runner import AuditFinding, make_finding, run_check

VALID_PRIV = base64.b64encode(bytes([11] * 32)).decode()
VALID_PUB = base64.b64encode(bytes([22] * 32)).decode()
VALID_PSK = base64.b64encode(bytes([33] * 32)).decode()


def _base_conf(
    *,
    priv: str | None = VALID_PRIV,
    addr: str | None = "10.64.1.2/32",
    dns: str | None = "10.64.0.1",
    mtu: str | None = None,
    pub: str | None = VALID_PUB,
    psk: str | None = None,
    endpoint: str | None = "193.138.218.71:51820",
    allowed: str | None = "0.0.0.0/0, ::/0",
    keepalive: str | None = None,
    prefix: str = "",
    newline: str = "\n",
    extra_iface: list[str] | None = None,
    extra_peer: list[str] | None = None,
    second_peer: bool = False,
) -> str:
    lines = ["[Interface]"]
    if priv is not None:
        lines.append(f"PrivateKey = {priv}")
    if addr is not None:
        lines.append(f"Address = {addr}")
    if dns is not None:
        lines.append(f"DNS = {dns}")
    if mtu is not None:
        lines.append(f"MTU = {mtu}")
    for line in (extra_iface or []):
        lines.append(line)
    lines.extend(["", "[Peer]"])
    if pub is not None:
        lines.append(f"PublicKey = {pub}")
    if psk is not None:
        lines.append(f"PresharedKey = {psk}")
    if endpoint is not None:
        lines.append(f"Endpoint = {endpoint}")
    if allowed is not None:
        lines.append(f"AllowedIPs = {allowed}")
    if keepalive is not None:
        lines.append(f"PersistentKeepalive = {keepalive}")
    for line in (extra_peer or []):
        lines.append(line)
    if second_peer:
        lines.extend(["", "[Peer]", f"PublicKey = {VALID_PUB}", "Endpoint = 198.51.100.2:51820"])
    return prefix + newline.join(lines) + newline


def _rust_accepts(cfg: dict[str, Any]) -> tuple[bool, str]:
    """Mirror of Rust TunnelConfig::resolve() requirements to detect Python<->Rust drift."""
    addrs = [a.strip() for raw in cfg.get("addresses", []) for a in str(raw).split(",") if a.strip()]
    has_v4 = False
    for a in addrs:
        ip_part = a.split("/", 1)[0]
        parts = ip_part.split(".")
        if len(parts) == 4 and all(p.isdigit() and 0 <= int(p) <= 255 for p in parts):
            has_v4 = True
    if not has_v4:
        return False, "Rust TunnelConfig requires at least one IPv4 address"
    peer = cfg.get("peer", {})
    for field_name, val in (("private_key", cfg.get("private_key")), ("peer.public_key", peer.get("public_key"))):
        try:
            if not val or len(base64.b64decode(str(val).strip(), validate=True)) != 32:
                return False, f"Rust TunnelConfig rejects invalid/empty {field_name}"
        except Exception:
            return False, f"Rust TunnelConfig rejects non-base64 {field_name}"
    psk = peer.get("preshared_key")
    if psk is not None and str(psk).strip():
        try:
            if len(base64.b64decode(str(psk).strip(), validate=True)) != 32:
                return False, "Rust TunnelConfig rejects invalid PresharedKey"
        except Exception:
            return False, "Rust TunnelConfig rejects non-base64 PresharedKey"
    ep = str(peer.get("endpoint") or "")
    if ":" not in ep:
        return False, "Rust TunnelConfig requires host:port endpoint"
    return True, "ok"


def run_suite(*, repro: str | None = None, live_config: str | None = None) -> list[AuditFinding]:
    suite = "fuzz_wg_conf"
    findings: list[AuditFinding] = []

    # (case_suffix, conf_text, expect_python_valid, severity, description)
    cases: list[tuple[str, str, bool, str, str]] = [
        ("utf8_bom_crlf", _base_conf(prefix="\ufeff", newline="\r\n"), True, "MEDIUM", "Notepad UTF-8 BOM + CRLF"),
        ("inline_hash_comments", _base_conf(extra_iface=["# full comment", "MTU = 1380 # inline"]), True, "MEDIUM", "Inline # comments"),
        ("semicolon_postup", _base_conf(extra_iface=["; comment", "PostUp = echo a; echo b"]), True, "LOW", "Semicolon comment vs PostUp"),
        ("repeated_list_keys", _base_conf(addr="10.64.1.2/32", extra_iface=["Address = fc00::2/128", "DNS = 1.1.1.1"]), True, "MEDIUM", "Repeated Address/DNS lines"),
        ("dual_stack_csv", _base_conf(addr="10.64.1.2/32, fc00:bbbb::2/128", dns="10.64.0.1, fc00::1"), True, "MEDIUM", "Dual-stack comma-separated"),
        ("multi_peer", _base_conf(second_peer=True), True, "LOW", "Multi-[Peer] sections"),
        ("with_psk_and_keepalive", _base_conf(psk=VALID_PSK, keepalive="25", mtu="1420"), True, "MEDIUM", "PSK + Keepalive + MTU"),
        ("case_insensitive_keys", "[interface]\nprivatekey = " + VALID_PRIV + "\naddress = 10.0.0.2/32\n[peer]\npublickey = " + VALID_PUB + "\nendpoint = 1.2.3.4:51820\n", True, "MEDIUM", "Lowercase section/keys"),
        ("hostname_endpoint", _base_conf(endpoint="us-nyc.prod.surfshark.com:51820"), True, "MEDIUM", "Hostname endpoint"),
        ("ipv6_endpoint", _base_conf(endpoint="[2001:db8::1]:51820"), True, "MEDIUM", "IPv6 bracketed endpoint"),
        ("placeholder_privkey", _base_conf(priv="<Your-Mullvad-PrivateKey>"), False, "HIGH", "Placeholder private key must fail"),
        ("short_privkey", _base_conf(priv="not-a-valid-key"), False, "HIGH", "Malformed private key must fail"),
        ("missing_peer", "[Interface]\nPrivateKey = " + VALID_PRIV + "\nAddress = 10.0.0.2/32\n", False, "HIGH", "Missing [Peer] must fail"),
        ("missing_endpoint", _base_conf(endpoint=None), False, "HIGH", "Missing Endpoint must fail"),
        # Crevice / parity cases: Python vs Rust agreement!
        ("missing_pubkey_parity", _base_conf(pub=None), False, "MEDIUM", "Missing PublicKey should be rejected at parse time (Rust rejects it)"),
        ("ipv6_only_addr_parity", _base_conf(addr="fc00:bbbb::2/128"), False, "MEDIUM", "IPv6-only Address accepted by Python but rejected by Rust core"),
        ("missing_addr_parity", _base_conf(addr=None), False, "MEDIUM", "Missing Address accepted by Python but rejected by Rust core"),
        ("bad_psk_parity", _base_conf(psk="not-valid-base64!"), False, "MEDIUM", "Invalid PresharedKey accepted by Python parser but rejected by Rust core"),
        ("endpoint_no_port_parity", _base_conf(endpoint="193.138.218.71"), False, "MEDIUM", "Endpoint without :port accepted by Python parser but rejected by Rust core"),
        ("mtu_non_numeric", _base_conf(mtu="auto"), True, "LOW", "Non-numeric MTU should not crash core_config"),
        ("mtu_extreme_low", _base_conf(mtu="576"), True, "LOW", "Low MTU value"),
        ("keepalive_zero", _base_conf(keepalive="0"), True, "LOW", "PersistentKeepalive = 0"),
    ]

    for suffix, conf_text, expect_valid, severity, desc in cases:
        case_id = f"{suite}.{suffix}"
        if repro and repro != case_id:
            continue

        def _check(text: str = conf_text, want_valid: bool = expect_valid, label: str = desc):
            try:
                parsed = parse_wireguard_conf(text)
            except ValueError as exc:
                if want_valid:
                    return ("FAIL", f"{label}: unexpectedly rejected by Python parser ({exc})", "")
                return ("PASS", f"Properly rejected: {exc}", "")

            cfg = core_config(text)
            rust_ok, rust_reason = _rust_accepts(cfg)
            if not want_valid:
                if not rust_ok:
                    return (
                        "FAIL",
                        f"Python/Rust validation drift: Python accepted `{label}`, but Rust TunnelConfig rejects it ({rust_reason})",
                        f"parsed_keys={list(parsed.keys())} core_config={cfg}",
                    )
                return ("FAIL", f"{label}: expected rejection but both Python & Rust accepted", "")
            if not rust_ok:
                return ("FAIL", f"{label}: Python accepted but Rust rejects ({rust_reason})", f"core_config={cfg}")
            return ("PASS", "ok", "")

        findings.append(run_check(case_id, suite, 0, _check, severity=severity, permutation={"case": suffix}))

    return findings

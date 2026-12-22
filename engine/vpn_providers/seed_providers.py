"""1-Config Seed -> All Live Servers adapters for AirVPN, Surfshark, and OVPN.

Drop a single `.conf` file once: MossDL extracts your persistent WireGuard
identity (PrivateKey, Address, optional PresharedKey, DNS, MTU) and combines
it with the provider's live public server list to unlock 1-click switching
across every server.
"""
from __future__ import annotations

import json
import urllib.request
from typing import Any

from .. import route_http
from ..wireguard_conf import parse_wireguard_conf

SEED_PROVIDERS = {"airvpn", "surfshark", "ovpn", "windscribe"}

AIRVPN_STATUS_URL = "https://airvpn.org/api/status/"
AIRVPN_UNIVERSAL_PUBKEY = "PyLCXAQT8KkM4T+dUsOQfn+Ub3pGxfGlxkIApuig+hk="
SURFSHARK_CLUSTERS_URL = "https://api.surfshark.com/v4/server/clusters/generic"
OVPN_ENTRY_URL = "https://www.ovpn.com/v2/api/client/entry"
WINDSCRIBE_SERVERS_URL = "https://assets.windscribe.com/serverlist/mob-v2/1/89941628"


def _get_json(url: str) -> Any:
    headers = {"Accept": "application/json", "User-Agent": "MossDL/0.3"}
    try:
        from curl_cffi import requests as cf_requests  # type: ignore
        resp = cf_requests.get(url, headers=headers, timeout=20, impersonate="chrome",
                               proxies=route_http.curl_proxies())
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code} from {url}")
        return resp.json()
    except ImportError:
        pass
    req = urllib.request.Request(url, method="GET", headers=headers)
    with route_http.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _split(value: str | None) -> list[str]:
    return [p.strip() for p in str(value or "").split(",") if p.strip()]


def register_from_seed(provider: str, conf_text: str) -> dict[str, Any]:
    parsed = parse_wireguard_conf(conf_text)
    iface = parsed["interface"]
    peer = parsed["peer"]
    defaults = {
        "airvpn": (["10.128.0.1"], 1320),
        "surfshark": (["162.252.172.57"], 1380),
        "ovpn": (["46.227.67.134", "192.165.9.158"], 1320),
        "windscribe": (["10.255.255.3"], 1380),
    }
    default_dns, default_mtu = defaults.get(provider, (["1.1.1.1"], 1380))
    mtu_raw = iface.get("MTU", "")
    mtu = int(mtu_raw) if mtu_raw.isdigit() else default_mtu
    device: dict[str, Any] = {
        "provider": provider,
        "device_name": f"{provider.upper()} (Seeded Key)",
        "private_key": iface["PrivateKey"],
        "addresses": _split(iface.get("Address")),
        "dns": _split(iface.get("DNS")) or default_dns,
        "mtu": mtu,
    }
    if peer.get("PresharedKey"):
        device["preshared_key"] = peer["PresharedKey"]
    if provider in {"airvpn", "windscribe"} and not device.get("preshared_key"):
        raise ValueError(f"{provider.upper()} WireGuard configs require a PresharedKey in [Peer].")
    return device


def fetch_routes(provider: str, credential_ref: str) -> list[dict[str, Any]]:
    if provider == "airvpn":
        return _airvpn_routes(credential_ref)
    if provider == "surfshark":
        return _surfshark_routes(credential_ref)
    if provider == "ovpn":
        return _ovpn_routes(credential_ref)
    if provider == "windscribe":
        return _windscribe_routes(credential_ref)
    raise ValueError(f"unsupported seed provider {provider!r}")


def _slug(text: str) -> str:
    s = "".join(ch if ch.isalnum() else "-" for ch in text.lower()).strip("-")
    while "--" in s:
        s = s.replace("--", "-")
    return s or "location"


def _airvpn_routes(credential_ref: str) -> list[dict[str, Any]]:
    data = _get_json(AIRVPN_STATUS_URL)
    best: dict[tuple[str, str], tuple[int, dict[str, Any]]] = {}
    for srv in data.get("servers") or []:
        if str(srv.get("health", "ok")).lower() != "ok":
            continue
        ip = srv.get("ip_v4_in3") or srv.get("ip_v4_in4") or srv.get("ip_v4_in1")
        country = str(srv.get("country_name") or "").strip()
        city = str(srv.get("location") or "").strip()
        if not ip or not country:
            continue
        load = int(srv.get("currentload", 100) or 100)
        key = (country, city)
        cur = best.get(key)
        if cur is None or load < cur[0]:
            best[key] = (load, {**srv, "_ip": ip})
    routes: list[dict[str, Any]] = []
    for (country, city), (_load, srv) in sorted(best.items()):
        routes.append({
            "id": f"wg-airvpn-{_slug(f'{country}-{city}')}",
            "kind": "wireguard",
            "tunnel": "core",
            "endpoint": f"{srv['_ip']}:1637",
            "region": f"{country} · {city}".strip(" ·"),
            "credential_ref": credential_ref,
            "peer_public_key": AIRVPN_UNIVERSAL_PUBKEY,
            "enabled": True,
        })
    return routes


def _surfshark_routes(credential_ref: str) -> list[dict[str, Any]]:
    data = _get_json(SURFSHARK_CLUSTERS_URL)
    items = data if isinstance(data, list) else []
    best: dict[tuple[str, str], tuple[int, dict[str, Any]]] = {}
    for srv in items:
        host = str(srv.get("connectionName") or "").strip()
        pubkey = str(srv.get("pubKey") or "").strip()
        country = str(srv.get("country") or "").strip()
        city = str(srv.get("location") or "").strip()
        if not host or not pubkey or not country:
            continue
        load = int(srv.get("load", 100) or 100)
        key = (country, city)
        cur = best.get(key)
        if cur is None or load < cur[0]:
            best[key] = (load, srv)
    routes: list[dict[str, Any]] = []
    for (country, city), (_load, srv) in sorted(best.items()):
        routes.append({
            "id": f"wg-surfshark-{_slug(f'{country}-{city}')}",
            "kind": "wireguard",
            "tunnel": "core",
            "endpoint": f"{srv['connectionName']}:51820",
            "region": f"{country} · {city}".strip(" ·"),
            "credential_ref": credential_ref,
            "peer_public_key": srv["pubKey"],
            "enabled": True,
        })
    return routes


def _ovpn_routes(credential_ref: str) -> list[dict[str, Any]]:
    data = _get_json(OVPN_ENTRY_URL)
    routes: list[dict[str, Any]] = []
    for dc in data.get("datacenters") or []:
        servers = [
            s for s in (dc.get("servers") or [])
            if s.get("online", True) and s.get("ip") and s.get("public_key")
        ]
        if not servers:
            continue
        best = min(servers, key=lambda s: int(s.get("load", 100) or 100))
        ports = best.get("wireguard_ports") or [9929]
        country = str(dc.get("country_name") or dc.get("country") or "").strip()
        city = str(dc.get("city") or dc.get("slug") or "").strip()
        routes.append({
            "id": f"wg-ovpn-{_slug(dc.get('slug') or f'{country}-{city}')}",
            "kind": "wireguard",
            "tunnel": "core",
            "endpoint": f"{best['ip']}:{int(ports[0])}",
            "region": f"{country} · {city}".strip(" ·"),
            "credential_ref": credential_ref,
            "peer_public_key": str(best["public_key"]),
            "enabled": True,
        })
    routes.sort(key=lambda r: r["region"])
    return routes


def _windscribe_routes(credential_ref: str) -> list[dict[str, Any]]:
    data = _get_json(WINDSCRIBE_SERVERS_URL)
    routes: list[dict[str, Any]] = []
    seen: set[str] = set()
    for region in data.get("data") or []:
        country = str(region.get("name") or "").strip()
        for grp in region.get("groups") or []:
            pubkey = str(grp.get("wg_pubkey") or "").strip()
            city = str(grp.get("city") or "").strip()
            nodes = [n for n in (grp.get("nodes") or []) if n.get("ip2") or n.get("ip3") or n.get("ip")]
            if not pubkey or not nodes:
                continue
            node = nodes[0]
            ip = str(node.get("ip2") or node.get("ip3") or node.get("ip")).strip()
            rid = f"wg-windscribe-{_slug(f'{country}-{city}')}"
            if rid in seen:
                continue
            seen.add(rid)
            routes.append({
                "id": rid,
                "kind": "wireguard",
                "tunnel": "core",
                "endpoint": f"{ip}:443",
                "region": f"{country} · {city}".strip(" ·"),
                "credential_ref": credential_ref,
                "peer_public_key": pubkey,
                "enabled": True,
            })
    routes.sort(key=lambda r: r["region"])
    return routes

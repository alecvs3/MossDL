"""NordVPN (NordLynx) native sign-in via Manual Access Token & live server list.

Exchanges a NordVPN Manual Access Token for the account's static
`nordlynx_private_key` via `GET /v1/users/services/credentials`, then builds
one lowest-load WireGuard route per city from NordVPN's public server API.
"""
from __future__ import annotations

import base64
import gzip
import json
import urllib.error
import urllib.request
from typing import Any

from .. import route_http

PROVIDER_ID = "nordvpn"
API = "https://api.nordvpn.com"


def _get_json(path: str, basic_token: str | None = None) -> Any:
    headers = {
        "Accept": "application/json",
        "Accept-Encoding": "gzip",
        "User-Agent": "MossDL/0.3",
    }
    if basic_token:
        auth = base64.b64encode(f"token:{basic_token}".encode("utf-8")).decode("ascii")
        headers["Authorization"] = f"Basic {auth}"
    req = urllib.request.Request(f"{API}{path}", method="GET", headers=headers)
    try:
        with route_http.urlopen(req, timeout=25) as response:
            raw = response.read()
            if response.headers.get("Content-Encoding", "").lower() == "gzip":
                raw = gzip.decompress(raw)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:200]
        if exc.code == 401:
            raise RuntimeError("NordVPN: Invalid or expired access token (HTTP 401)") from None
        raise RuntimeError(f"NordVPN: {detail} (HTTP {exc.code})") from None
    return json.loads(raw) if raw else {}


def register(params: dict[str, Any]) -> dict[str, Any]:
    token = str(params.get("access_token") or params.get("account_number") or "").strip()
    if not token:
        raise ValueError("NordVPN Manual Access Token is required")
    creds = _get_json("/v1/users/services/credentials", basic_token=token)
    private_key = creds.get("nordlynx_private_key")
    if not private_key:
        raise RuntimeError("NordVPN credentials response did not include nordlynx_private_key")
    return {
        "provider": PROVIDER_ID,
        "access_token": token,
        "device_name": "NordLynx",
        "private_key": private_key,
        "addresses": ["10.5.0.2/16"],
        "dns": ["103.86.96.100", "103.86.99.100"],
        "mtu": 1380,
    }


def unregister(_device: dict[str, Any]) -> None:
    # NordLynx uses a single static account private key; no device slot to revoke.
    return None


def server_list() -> list[dict[str, Any]]:
    data = _get_json("/v1/servers?limit=0&filters[servers_technologies][identifier]=wireguard_udp")
    return data if isinstance(data, list) else []


def _extract_wg_pubkey(server: dict[str, Any]) -> str | None:
    for tech in server.get("technologies") or []:
        if tech.get("identifier") == "wireguard_udp":
            for meta in tech.get("metadata") or []:
                if meta.get("name") == "public_key" and meta.get("value"):
                    return str(meta["value"])
    return None


def city_routes(servers: list[dict[str, Any]], credential_ref: str) -> list[dict[str, Any]]:
    best: dict[tuple[str, str], tuple[int, dict[str, Any], str]] = {}
    for srv in servers:
        if srv.get("status") != "online" or not srv.get("station"):
            continue
        pubkey = _extract_wg_pubkey(srv)
        if not pubkey:
            continue
        locs = srv.get("locations") or []
        if not locs:
            continue
        country_obj = locs[0].get("country") or {}
        country = str(country_obj.get("name") or "").strip()
        city = str((country_obj.get("city") or {}).get("name") or "").strip()
        if not country:
            continue
        key = (country, city)
        load = int(srv.get("load", 100) or 100)
        current = best.get(key)
        if current is None or load < current[0]:
            best[key] = (load, srv, pubkey)

    routes: list[dict[str, Any]] = []
    for (country, city), (_load, srv, pubkey) in sorted(best.items()):
        slug = f"{country}-{city}".lower()
        slug = "".join(ch if ch.isalnum() else "-" for ch in slug).strip("-")
        while "--" in slug:
            slug = slug.replace("--", "-")
        routes.append({
            "id": f"wg-{PROVIDER_ID}-{slug}",
            "kind": "wireguard",
            "tunnel": "core",
            "endpoint": f"{srv['station']}:51820",
            "region": f"{country} · {city}".strip(" ·"),
            "credential_ref": credential_ref,
            "peer_public_key": pubkey,
            "enabled": True,
        })
    return routes

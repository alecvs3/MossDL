"""IPVanish Tier A native WireGuard integration via `api.ipvanish.com/api/v3`.

Implements the verified v3 flow:
1. `POST /api/v3/login` -> `access_token` + `refresh_token`
2. `GET /api/v3/servers?simple_type=true` -> 3,500+ servers with capacity & city
3. Just-in-time `POST /api/v3/wireguard` with a freshly generated Curve25519
   public key -> returns WireGuard `Interface` + `Peer` config for `transfer-core`.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
import uuid
from typing import Any

from .. import mullvad, route_http

PROVIDER_ID = "ipvanish"
API_BASE = "https://api.ipvanish.com/api/v3"
APP_API_KEY = "619a91cf2e398a46dcc97bb961f3a23b"
CLIENT_NAME = "IPVanish 4.3.33"
USER_AGENT = "IPVanish 4.3.33 (Windows)"


def _request(method: str, path: str, *, api_version: str = "3.4", body: dict[str, Any] | None = None, bearer: str | None = None) -> Any:
    url = f"{API_BASE}{path}"
    headers = {
        "X-API-Key": APP_API_KEY,
        "X-API-Version": api_version,
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
    }
    if body is not None:
        headers["Content-Type"] = "application/json"
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"

    # Prefer curl_cffi for Cloudflare TLS compatibility if installed.
    try:
        from curl_cffi import requests as cf_requests  # type: ignore
        resp = cf_requests.request(method, url, headers=headers, json=body, timeout=25, impersonate="chrome",
                                   proxies=route_http.curl_proxies())
        if resp.status_code >= 400:
            raise RuntimeError(f"IPVanish API error (HTTP {resp.status_code}): {resp.text[:220]}")
        return resp.json() if resp.text else {}
    except ImportError:
        pass

    req = urllib.request.Request(
        url,
        method=method,
        headers=headers,
        data=json.dumps(body).encode("utf-8") if body is not None else None,
    )
    try:
        with route_http.urlopen(req, timeout=25) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:220]
        if exc.code == 401:
            raise RuntimeError("IPVanish: Invalid email or password (HTTP 401)") from None
        raise RuntimeError(f"IPVanish API error (HTTP {exc.code}): {detail}") from None
    return json.loads(raw) if raw else {}


def register(params: dict[str, Any]) -> dict[str, Any]:
    username = str(params.get("username") or "").strip()
    password = str(params.get("password") or "").strip()
    if not username or not password:
        raise ValueError("IPVanish email and password are required")
    res = _request("POST", "/login", api_version="3.4", body={
        "client": CLIENT_NAME,
        "os": "Windows",
        "username": username,
        "password": password,
        "api_key": APP_API_KEY,
    })
    access_token = res.get("access_token")
    if not access_token:
        raise RuntimeError("IPVanish login did not return an access_token")
    return {
        "provider": PROVIDER_ID,
        "email": res.get("email") or username,
        "device_name": res.get("email") or username,
        "access_token": access_token,
        "refresh_token": res.get("refresh_token"),
        "access_expire_epoch": float(res.get("access_expire_epoch") or (time.time() + 3600)),
        "client_uuid": str(uuid.uuid4()),
    }


def _ensure_token(device: dict[str, Any]) -> str:
    now = time.time()
    token = device.get("access_token")
    exp = float(device.get("access_expire_epoch") or 0)
    if token and (exp - now) > 120:
        return str(token)
    refresh = device.get("refresh_token")
    if not refresh:
        return str(token or "")
    res = _request("POST", "/login", api_version="3.4", body={
        "client": CLIENT_NAME,
        "os": "Windows",
        "refresh_token": refresh,
        "api_key": APP_API_KEY,
    })
    if res.get("access_token"):
        device["access_token"] = res["access_token"]
        device["refresh_token"] = res.get("refresh_token") or refresh
        device["access_expire_epoch"] = float(res.get("access_expire_epoch") or (now + 3600))
    return str(device["access_token"])


def unregister(_device: dict[str, Any]) -> None:
    return None


def server_list(bearer: str | None = None) -> list[dict[str, Any]]:
    data = _request("GET", "/servers?simple_type=true", api_version="3.5", bearer=bearer)
    if isinstance(data, list):
        return data
    return list(data.get("servers") or [])


def city_routes(servers: list[dict[str, Any]], credential_ref: str) -> list[dict[str, Any]]:
    best: dict[tuple[str, str], tuple[int, dict[str, Any]]] = {}
    for srv in servers:
        if srv.get("maintenance"):
            continue
        hostname = str(srv.get("name") or "").strip()
        ip = str(srv.get("ip_address") or "").strip()
        country = str(srv.get("country") or "").strip()
        city = str(srv.get("city") or "").strip()
        if not hostname or not ip or not country:
            continue
        cap = int(srv.get("capacity", 100) or 100)
        key = (country, city)
        cur = best.get(key)
        if cur is None or cap < cur[0]:
            best[key] = (cap, srv)

    routes: list[dict[str, Any]] = []
    for (country, city), (_cap, srv) in sorted(best.items()):
        slug = f"{country}-{city}".lower()
        slug = "".join(ch if ch.isalnum() else "-" for ch in slug).strip("-")
        while "--" in slug:
            slug = slug.replace("--", "-")
        routes.append({
            "id": f"wg-{PROVIDER_ID}-{slug}",
            "kind": "wireguard",
            "tunnel": "core",
            "endpoint": f"{srv['ip_address']}:51820",
            "region": f"{country} · {city}".strip(" ·"),
            "credential_ref": credential_ref,
            # Store server hostname for just-in-time POST /api/v3/wireguard provisioning.
            "peer_public_key": f"ipv-host:{srv['name']}",
            "enabled": True,
        })
    return routes


def prepare_tunnel_config(profile: dict[str, Any], device: dict[str, Any]) -> dict[str, Any]:
    """Just-in-time `POST /api/v3/wireguard` with a fresh Curve25519 keypair."""
    raw_host = str(profile.get("peer_public_key") or "")
    server_name = raw_host.removeprefix("ipv-host:") if raw_host.startswith("ipv-host:") else raw_host
    if not server_name:
        raise RuntimeError(f"IPVanish route {profile.get('id')!r} missing server hostname")

    token = _ensure_token(device)
    # IPVanish rejects reused public keys (`wg_public_key is already in use`),
    # so always generate a fresh Curve25519 keypair per connection.
    private_key, public_key = mullvad.keypair()
    res = _request("POST", "/wireguard", api_version="3.4", bearer=token, body={
        "server": server_name,
        "publickey": public_key,
        "api_key": APP_API_KEY,
        "UUID": device.get("client_uuid") or str(uuid.uuid4()),
        "allowlan": 0,
    })
    cfg = res.get("config") or {}
    iface = cfg.get("Interface") or {}
    peer = cfg.get("Peer") or {}
    addr = iface.get("Address")
    peer_pub = peer.get("PublicKey")
    peer_ep = peer.get("Endpoint")
    if not addr or not peer_pub or not peer_ep:
        raise RuntimeError("IPVanish WireGuard provisioning returned incomplete config")
    addresses = [addr] if isinstance(addr, str) else list(addr)
    dns_raw = iface.get("DNS") or ["198.18.0.1", "198.18.0.2"]
    dns = [dns_raw] if isinstance(dns_raw, str) else list(dns_raw)
    return {
        "private_key": private_key,
        "addresses": addresses,
        "dns": dns,
        "mtu": 1360,
        "peer": {
            "public_key": str(peer_pub),
            "endpoint": str(peer_ep),
            "persistent_keepalive": 25,
        },
    }

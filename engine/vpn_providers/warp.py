"""Cloudflare WARP 1-click free registration via Cloudflare's client API.

Generates a local WireGuard keypair, registers an anonymous free device, enables
WARP, and extracts the 3-byte `client_id` (`reserved` header) required by
Cloudflare's WireGuard edge routers.
"""
from __future__ import annotations

import base64
import datetime
import json
import urllib.error
import urllib.request
from typing import Any

from .. import mullvad, route_http

PROVIDER_ID = "warp"
API_BASE = "https://api.cloudflareclient.com/v0a2158"
CF_CLIENT_VERSION = "a-6.10-2158"
USER_AGENT = "okhttp/3.12.1"
DEFAULT_ENDPOINT = "engage.cloudflareclient.com:2408"
DEFAULT_PEER_PUBKEY = "bmXOC+F1FxEMF9dyiK2H5/1SUtzH0JuVo51h2wPfgyo="


def _headers(token: str | None = None) -> dict[str, str]:
    hdrs = {
        "Content-Type": "application/json; charset=UTF-8",
        "Accept": "application/json",
        "CF-Client-Version": CF_CLIENT_VERSION,
        "User-Agent": USER_AGENT,
    }
    if token:
        hdrs["Authorization"] = f"Bearer {token}"
    return hdrs


def _request_json(method: str, path: str, body: dict[str, Any], token: str | None = None) -> dict[str, Any]:
    url = f"{API_BASE}{path}"
    hdrs = _headers(token)
    # Prefer curl_cffi for JA3/TLS compatibility with Cloudflare's edge when available.
    try:
        from curl_cffi import requests as cf_requests  # type: ignore
        resp = cf_requests.request(method, url, headers=hdrs, json=body, timeout=20, impersonate="chrome",
                                   proxies=route_http.curl_proxies())
        if resp.status_code >= 400:
            raise RuntimeError(f"Cloudflare WARP API error (HTTP {resp.status_code}): {resp.text[:240]}")
        return resp.json() if resp.text else {}
    except ImportError:
        pass

    req = urllib.request.Request(url, method=method, headers=hdrs, data=json.dumps(body).encode("utf-8"))
    try:
        with route_http.urlopen(req, timeout=20) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:240]
        raise RuntimeError(f"Cloudflare WARP API error (HTTP {exc.code}): {detail}") from None
    return json.loads(raw) if raw else {}


def decode_reserved(client_id_b64: str | None) -> list[int] | None:
    if not client_id_b64:
        return None
    try:
        raw = base64.b64decode(client_id_b64)
        if len(raw) >= 3:
            return [int(raw[0]), int(raw[1]), int(raw[2])]
    except Exception:
        return None
    return None


def register(_params: dict[str, Any] | None = None) -> dict[str, Any]:
    private_key, public_key = mullvad.keypair()
    tos = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    reg = _request_json("POST", "/reg", {
        "key": public_key,
        "install_id": "",
        "fcm_token": "",
        "tos": tos,
        "type": "Android",
        "locale": "en_US",
    })
    device_id = reg.get("id")
    token = reg.get("token")
    if not device_id or not token:
        raise RuntimeError("Cloudflare WARP registration did not return device credentials")
    # Explicitly enable WARP routing on the newly registered device.
    try:
        _request_json("PATCH", f"/reg/{device_id}", {"warp_enabled": True}, token=token)
    except Exception:
        pass

    cfg = reg.get("config") or {}
    iface_addrs = (cfg.get("interface") or {}).get("addresses") or {}
    v4 = iface_addrs.get("v4") or "172.16.0.2"
    v6 = iface_addrs.get("v6")
    addresses = [f"{v4}/32" if "/" not in v4 else v4]
    if v6:
        addresses.append(f"{v6}/128" if "/" not in v6 else v6)

    peers = cfg.get("peers") or [{}]
    peer0 = peers[0] if peers else {}
    ep = peer0.get("endpoint") or {}
    endpoint = ep.get("v4") or ep.get("host") or DEFAULT_ENDPOINT
    if ":" not in endpoint:
        endpoint = f"{endpoint}:2408"
    peer_pub = peer0.get("public_key") or DEFAULT_PEER_PUBKEY
    reserved = decode_reserved(cfg.get("client_id"))

    return {
        "provider": PROVIDER_ID,
        "device_id": device_id,
        "device_name": "Cloudflare WARP (Free)",
        "token": token,
        "private_key": private_key,
        "addresses": addresses,
        "dns": ["1.1.1.1", "1.0.0.1"],
        "mtu": 1280,
        "reserved": reserved,
        "endpoint": endpoint,
        "peer_public_key": peer_pub,
    }


def unregister(_device: dict[str, Any]) -> None:
    # Anonymous WARP registrations have no account slot limit to free.
    return None


def routes(device: dict[str, Any], credential_ref: str) -> list[dict[str, Any]]:
    return [{
        "id": "wg-warp-anycast",
        "kind": "wireguard",
        "tunnel": "core",
        "endpoint": device.get("endpoint") or DEFAULT_ENDPOINT,
        "region": "Cloudflare Anycast (Nearest Edge)",
        "credential_ref": credential_ref,
        "peer_public_key": device.get("peer_public_key") or DEFAULT_PEER_PUBKEY,
        "enabled": True,
    }]

"""IVPN native account sign-in & WireGuard server discovery.

Uses IVPN's documented v4 session API (account ID + optional 2FA TOTP) and
public v5/servers.json list. Default IVPN WireGuard port is UDP 2049.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from .. import mullvad, route_http

PROVIDER_ID = "ivpn"
API = "https://api.ivpn.net"
DEFAULT_PORT = 2049


def _call(method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    req = urllib.request.Request(
        f"{API}{path}",
        method=method,
        headers=headers,
        data=json.dumps(body).encode("utf-8") if body is not None else None,
    )
    try:
        with route_http.urlopen(req, timeout=20) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(detail)
            detail = parsed.get("message") or detail
        except ValueError:
            pass
        raise RuntimeError(f"IVPN: {detail} (HTTP {exc.code})") from None
    return json.loads(raw) if raw else {}


def register(params: dict[str, Any]) -> dict[str, Any]:
    account_id = str(params.get("account_number") or params.get("account_id") or "").strip()
    if not account_id:
        raise ValueError("IVPN account ID (e.g. i-XXXX-XXXX-XXXX) is required")
    private_key, public_key = mullvad.keypair()
    payload: dict[str, Any] = {
        "account_id": account_id,
        "wg_public_key": public_key,
        "force": bool(params.get("force", False)),
    }
    totp = str(params.get("totp") or params.get("confirmation") or "").strip()
    if totp:
        payload["confirmation"] = totp
    res = _call("POST", "/v4/session/new", payload)
    status_code = res.get("status")
    if status_code and int(status_code) != 200:
        msg = res.get("message") or f"IVPN session error (status {status_code})"
        raise RuntimeError(msg)
    session_token = res.get("token")
    wg = res.get("wireguard") or {}
    ip_addr = wg.get("ip_address")
    if not session_token or not ip_addr:
        raise RuntimeError("IVPN did not return a WireGuard IP address or session token")
    return {
        "provider": PROVIDER_ID,
        "account_id": account_id,
        "session_token": session_token,
        "device_name": res.get("device_name") or account_id,
        "private_key": private_key,
        "addresses": [f"{ip_addr}/32" if "/" not in ip_addr else ip_addr],
        "dns": ["172.16.0.1"],
        "mtu": 1380,
    }


def unregister(device: dict[str, Any]) -> None:
    token = device.get("session_token")
    if not token:
        return
    try:
        _call("POST", "/v4/session/delete", {"session_token": token})
    except RuntimeError as exc:
        if "HTTP 401" in str(exc) or "HTTP 404" in str(exc):
            return
        raise


def server_list() -> dict[str, Any]:
    return _call("GET", "/v5/servers.json")


def city_routes(servers: dict[str, Any], credential_ref: str, port: int = DEFAULT_PORT) -> list[dict[str, Any]]:
    routes: list[dict[str, Any]] = []
    seen: set[str] = set()
    for gw in servers.get("wireguard") or []:
        hosts = [h for h in (gw.get("hosts") or []) if h.get("host") and h.get("public_key")]
        if not hosts:
            continue
        best = min(hosts, key=lambda h: float(h.get("load", 50) or 50))
        cc = str(gw.get("country_code") or "").lower()
        city = str(gw.get("city") or gw.get("gateway") or "").strip()
        slug = f"{cc}-{city}".lower()
        slug = "".join(ch if ch.isalnum() else "-" for ch in slug).strip("-")
        while "--" in slug:
            slug = slug.replace("--", "-")
        route_id = f"wg-{PROVIDER_ID}-{slug}"
        if route_id in seen:
            continue
        seen.add(route_id)
        country = str(gw.get("country") or cc.upper()).strip()
        routes.append({
            "id": route_id,
            "kind": "wireguard",
            "tunnel": "core",
            "endpoint": f"{best['host']}:{port}",
            "region": f"{country} · {city}".strip(" ·"),
            "credential_ref": credential_ref,
            "peer_public_key": best["public_key"],
            "enabled": True,
        })
    routes.sort(key=lambda r: r["region"])
    return routes

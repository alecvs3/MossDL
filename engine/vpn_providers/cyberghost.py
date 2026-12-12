"""CyberGhost Tier A native WireGuard integration via v2 REST API + :1337/addKey.

Matches CyberGhost's official Linux CLI v2 flow:
1. `POST /v2/my/account/jwt` -> Bearer JWT
2. `GET /v2/my/account` -> userId, planId, lat/lon
3. `POST /v2/my/devices` -> device `token` + `secret`
4. `GET /v2/my/servers/filters/73` + `74` -> lowest-load WireGuard node per country/city
5. Just-in-time `GET https://<instance>.cg-dialup.net:1337/addKey?pubkey=...`
   (`Basic token:secret`) -> `peer_ip`, `server_key`, `server_port`, `dns_servers`
"""
from __future__ import annotations

import base64
import json
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .. import mullvad, route_http

PROVIDER_ID = "cyberghost"
API_BASE = "https://v2-api.cyberghostvpn.com/v2"
APP_KEY = "QzgDsDNUXlgF9jehkTHHtBJwwI4RyInkZQDRJfLyz"
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/69.0.3497.100 Safari/537.36"


def _api(method: str, path: str, body: dict[str, Any] | None = None, jwt: str | None = None) -> Any:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "x-app-key": APP_KEY,
        "User-Agent": USER_AGENT,
    }
    if jwt:
        headers["Authorization"] = f"Bearer {jwt}"
    req = urllib.request.Request(
        f"{API_BASE}{path}",
        method=method,
        headers=headers,
        data=json.dumps(body).encode("utf-8") if body is not None else None,
    )
    try:
        with route_http.urlopen(req, timeout=20) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")
        try:
            parsed = json.loads(detail)
            detail = parsed.get("errorMessage") or parsed.get("message") or detail
        except ValueError:
            pass
        raise RuntimeError(f"CyberGhost: {detail} (HTTP {exc.code})") from None
    return json.loads(raw) if raw else {}


def _login_jwt(username: str, password: str) -> str:
    res = _api("POST", "/my/account/jwt?language=en", {"userName": username, "password": password})
    jwt = res.get("jwt")
    if not jwt:
        raise RuntimeError("CyberGhost did not return a JWT token")
    return str(jwt)


def register(params: dict[str, Any]) -> dict[str, Any]:
    username = str(params.get("username") or "").strip()
    password = str(params.get("password") or "").strip()
    if not username or not password:
        raise ValueError("CyberGhost username and password are required")
    jwt = _login_jwt(username, password)
    account = _api("GET", "/my/account?fields=(id,userName,location,activeProduct.plan)&language=en", jwt=jwt)
    user_id = account.get("id")
    plan = (account.get("activeProduct") or {}).get("plan") or {}
    plan_id = plan.get("id")
    loc = account.get("location") or {}
    lat = loc.get("latitude", 0)
    lon = loc.get("longitude", 0)

    machine = f"mossdl-{socket.gethostname()[:24]}"
    dev = _api("POST", "/my/devices", {"data": {"linuxApp": True, "machineName": machine}}, jwt=jwt)
    token = dev.get("token")
    secret = dev.get("secret") or dev.get("tokenSecret")
    if not token or not secret:
        raise RuntimeError("CyberGhost device registration did not return token/secret")

    return {
        "provider": PROVIDER_ID,
        "username": username,
        "password": password,
        "jwt": jwt,
        "device_id": dev.get("id"),
        "device_name": dev.get("name") or machine,
        "token": token,
        "secret": secret,
        "user_id": user_id,
        "plan_id": plan_id,
        "lat": lat,
        "lon": lon,
    }


def unregister(device: dict[str, Any]) -> None:
    device_id = device.get("device_id")
    if not device_id:
        return
    try:
        jwt = _login_jwt(str(device["username"]), str(device["password"]))
        _api("DELETE", f"/my/devices/{device_id}", jwt=jwt)
    except Exception:
        return


def fetch_routes(device: dict[str, Any], credential_ref: str) -> list[dict[str, Any]]:
    jwt = device.get("jwt") or _login_jwt(str(device["username"]), str(device["password"]))
    base_q = urllib.parse.urlencode({
        "filter_protocol": "wireguard",
        "filter_user_plans_id": device.get("plan_id") or "",
        "filter_user_id": device.get("user_id") or "",
        "filter_user_latitude": device.get("lat") or 0,
        "filter_user_longitude": device.get("lon") or 0,
    })
    try:
        countries = _api("GET", f"/my/servers/filters/73?{base_q}", jwt=jwt)
    except RuntimeError as exc:
        if "HTTP 401" in str(exc):
            jwt = _login_jwt(str(device["username"]), str(device["password"]))
            countries = _api("GET", f"/my/servers/filters/73?{base_q}", jwt=jwt)
        else:
            raise

    country_list = countries if isinstance(countries, list) else (countries.get("items") or countries.get("countries") or [])
    routes: list[dict[str, Any]] = []
    seen: set[str] = set()
    # Query top WireGuard countries (bounded to keep login responsive).
    for c in country_list[:40]:
        cc = str(c.get("countryCode") or c.get("code") or c.get("id") or "").strip().upper()
        country_name = str(c.get("name") or c.get("displayName") or cc).strip()
        if not cc:
            continue
        q74 = urllib.parse.urlencode({
            "filter_protocol": "wireguard",
            "filter_country": cc,
            "filter_user_id": device.get("user_id") or "",
            "filter_user_latitude": device.get("lat") or 0,
            "filter_user_longitude": device.get("lon") or 0,
        })
        try:
            servers = _api("GET", f"/my/servers/filters/74?{q74}", jwt=jwt)
        except Exception:
            continue
        items = servers if isinstance(servers, list) else (servers.get("items") or servers.get("servers") or [])
        best_by_city: dict[str, tuple[float, dict[str, Any]]] = {}
        for srv in items:
            name = str(srv.get("name") or "").strip()
            if not name:
                continue
            city = str(srv.get("city") or srv.get("displayName") or country_name).strip()
            max_u = max(1.0, float(srv.get("Max_Users") or srv.get("maxUsers") or 100))
            load = float(srv.get("totalusers") or srv.get("totalUsers") or 0) / max_u
            cur = best_by_city.get(city)
            if cur is None or load < cur[0]:
                best_by_city[city] = (load, srv)
        for city, (_load, srv) in sorted(best_by_city.items()):
            slug = f"{cc}-{city}".lower()
            slug = "".join(ch if ch.isalnum() else "-" for ch in slug).strip("-")
            while "--" in slug:
                slug = slug.replace("--", "-")
            rid = f"wg-{PROVIDER_ID}-{slug}"
            if rid in seen:
                continue
            seen.add(rid)
            host = f"{srv['name']}.cg-dialup.net"
            routes.append({
                "id": rid,
                "kind": "wireguard",
                "tunnel": "core",
                "endpoint": f"{host}:1337",
                "region": f"{country_name} · {city}".strip(" ·"),
                "credential_ref": credential_ref,
                "peer_public_key": f"cg-host:{host}",
                "enabled": True,
            })
    routes.sort(key=lambda r: r["region"])
    return routes


def prepare_tunnel_config(profile: dict[str, Any], device: dict[str, Any]) -> dict[str, Any]:
    """Just-in-time `:1337/addKey` negotiation against the target CyberGhost node."""
    endpoint = str(profile.get("endpoint") or "")
    host = endpoint.rsplit(":", 1)[0]
    private_key, public_key = mullvad.keypair()
    auth_raw = f"{device['token']}:{device['secret']}".encode("utf-8")
    auth_hdr = "Basic " + base64.b64encode(auth_raw).decode("ascii")
    query = urllib.parse.urlencode({"pubkey": public_key})
    url = f"https://{host}:1337/addKey?{query}"

    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    req = urllib.request.Request(url, method="GET", headers={"Authorization": auth_hdr, "Accept": "application/json"})
    try:
        opener = route_http.opener(urllib.request.HTTPSHandler(context=ctx))
        with opener.open(req, timeout=15.0) as resp:
            body = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:200]
        raise RuntimeError(f"CyberGhost addKey failed (HTTP {exc.code}): {detail}") from None

    data = json.loads(body)
    if data.get("status") != "OK":
        raise RuntimeError(f"CyberGhost addKey rejected: {data.get('message') or body[:200]}")

    peer_ip = str(data["peer_ip"])
    server_port = int(data["server_port"])
    return {
        "private_key": private_key,
        "addresses": [f"{peer_ip}/32" if "/" not in peer_ip else peer_ip],
        "dns": list(data.get("dns_servers") or ["10.101.0.243"]),
        "mtu": 1380,
        "peer": {
            "public_key": str(data["server_key"]),
            "endpoint": f"{host}:{server_port}",
            "persistent_keepalive": 25,
        },
    }

"""Private Internet Access (PIA) native sign-in & just-in-time WireGuard `addKey`.

Implements the official `pia-foss/manual-connections` flow:
1. `POST https://www.privateinternetaccess.com/api/client/v2/token` (24h token)
2. `GET https://serverlist.piaservers.net/vpninfo/servers/v6` (line-1 JSON)
3. Just-in-time `GET https://<cn>:1337/addKey?pt=<token>&pubkey=<pubkey>`
   connected directly to `<server_ip>:1337` with TLS SNI=`<cn>` right before
   starting the userspace WireGuard tunnel.
"""
from __future__ import annotations

import http.client
import json
import socket
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .. import mullvad, route_http

PROVIDER_ID = "pia"
TOKEN_URL = "https://www.privateinternetaccess.com/api/client/v2/token"
SERVERS_URL = "https://serverlist.piaservers.net/vpninfo/servers/v6"
TOKEN_TTL_SECONDS = 20 * 3600  # refresh before 24h expiry


def fetch_token(username: str, password: str) -> str:
    body = urllib.parse.urlencode({"username": username, "password": password}).encode("utf-8")
    req = urllib.request.Request(
        TOKEN_URL,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        data=body,
    )
    try:
        with route_http.urlopen(req, timeout=20) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:200]
        if exc.code == 401:
            raise RuntimeError("PIA: Invalid username or password (HTTP 401)") from None
        raise RuntimeError(f"PIA token error (HTTP {exc.code}): {detail}") from None
    data = json.loads(raw) if raw else {}
    token = data.get("token")
    if not token:
        raise RuntimeError("PIA did not return an authentication token")
    return str(token)


def register(params: dict[str, Any]) -> dict[str, Any]:
    username = str(params.get("username") or "").strip()
    password = str(params.get("password") or "").strip()
    if not username or not password:
        raise ValueError("PIA username (pXXXXXXX) and password are required")
    token = fetch_token(username, password)
    return {
        "provider": PROVIDER_ID,
        "username": username,
        "password": password,
        "token": token,
        "token_fetched_at": time.time(),
        "device_name": username,
    }


def unregister(_device: dict[str, Any]) -> None:
    return None


def server_list() -> dict[str, Any]:
    req = urllib.request.Request(SERVERS_URL, method="GET", headers={"Accept": "application/json"})
    with route_http.urlopen(req, timeout=20) as response:
        text = response.read().decode("utf-8", "replace")
    # PIA's v6 serverlist appends a blank line + cryptographic signature after line 1.
    first_line = text.splitlines()[0] if text else "{}"
    return json.loads(first_line)


def city_routes(servers: dict[str, Any], credential_ref: str) -> list[dict[str, Any]]:
    routes: list[dict[str, Any]] = []
    for region in servers.get("regions") or []:
        if region.get("offline"):
            continue
        wg_servers = (region.get("servers") or {}).get("wg") or []
        if not wg_servers:
            continue
        srv = wg_servers[0]
        ip = srv.get("ip")
        cn = srv.get("cn")
        if not ip or not cn:
            continue
        rid = str(region.get("id") or "").strip().lower()
        name = str(region.get("name") or rid).strip()
        routes.append({
            "id": f"wg-{PROVIDER_ID}-{rid}",
            "kind": "wireguard",
            "tunnel": "core",
            "endpoint": f"{ip}:1337",
            "region": name,
            "credential_ref": credential_ref,
            # Store the TLS Common Name (SNI) in peer_public_key with a prefix
            # until just-in-time addKey resolves the live server_key.
            "peer_public_key": f"pia-cn:{cn}",
            "enabled": True,
        })
    routes.sort(key=lambda r: r["region"])
    return routes


class _PinnedIPHTTPSConnection(http.client.HTTPSConnection):
    """Connects TCP directly to `connect_ip` while sending TLS SNI = `sni_host`."""

    def __init__(self, connect_ip: str, port: int, sni_host: str, context: ssl.SSLContext, timeout: float = 15.0):
        super().__init__(sni_host, port=port, timeout=timeout, context=context)
        self._connect_ip = connect_ip
        self._sni_host = sni_host

    def connect(self) -> None:
        raw_sock = socket.create_connection((self._connect_ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(raw_sock, server_hostname=self._sni_host)


def prepare_tunnel_config(profile: dict[str, Any], device: dict[str, Any]) -> dict[str, Any]:
    """Just-in-time `addKey` call against the target PIA WireGuard node."""
    endpoint = str(profile.get("endpoint") or "")
    host_ip = endpoint.rsplit(":", 1)[0]
    raw_cn = str(profile.get("peer_public_key") or "")
    cn = raw_cn.removeprefix("pia-cn:") if raw_cn.startswith("pia-cn:") else host_ip

    token = device.get("token")
    fetched_at = float(device.get("token_fetched_at") or 0.0)
    if not token or (time.time() - fetched_at) > TOKEN_TTL_SECONDS:
        token = fetch_token(str(device["username"]), str(device["password"]))
        device["token"] = token
        device["token_fetched_at"] = time.time()

    private_key, public_key = mullvad.keypair()
    query = urllib.parse.urlencode({"pt": token, "pubkey": public_key})
    # PIA server nodes on :1337 present certificates signed by PIA's private RSA-4096 CA
    # (not in the OS trust store); isolate unverified TLS strictly to this addKey call.
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    conn = _PinnedIPHTTPSConnection(host_ip, 1337, cn, ctx, timeout=15.0)
    try:
        conn.request("GET", f"/addKey?{query}", headers={"Host": f"{cn}:1337", "Accept": "application/json"})
        resp = conn.getresponse()
        body = resp.read().decode("utf-8", "replace")
        if resp.status != 200:
            raise RuntimeError(f"PIA addKey failed (HTTP {resp.status}): {body[:200]}")
    finally:
        conn.close()

    data = json.loads(body)
    if data.get("status") != "OK":
        raise RuntimeError(f"PIA addKey rejected: {data.get('message') or body[:200]}")

    peer_ip = str(data["peer_ip"])
    server_port = int(data.get("server_port") or 1337)
    return {
        "private_key": private_key,
        "addresses": [f"{peer_ip}/32" if "/" not in peer_ip else peer_ip],
        "dns": list(data.get("dns_servers") or ["10.0.0.243"]),
        "mtu": 1380,
        "peer": {
            "public_key": str(data["server_key"]),
            "endpoint": f"{host_ip}:{server_port}",
            "persistent_keepalive": 25,
        },
    }

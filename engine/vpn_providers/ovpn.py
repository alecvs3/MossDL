"""OVPN Tier A native WireGuard integration via `v4/api/keys` + `v2/api/client/entry`.

Registers a locally generated Curve25519 WireGuard public key directly on the
user's OVPN account (`POST https://www.ovpn.com/v4/api/keys`), receives the
assigned IPv4/IPv6 tunnel addresses, and loads all 96 live servers from
`GET https://www.ovpn.com/v2/api/client/entry` on UDP port 9929 (MTU 1320).
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from .. import mullvad, route_http
from . import seed_providers

PROVIDER_ID = "ovpn"
KEYS_URL = "https://www.ovpn.com/v4/api/keys"
ENTRY_URL = "https://www.ovpn.com/v2/api/client/entry"
DEFAULT_DNS = ["46.227.67.134", "192.165.9.158"]
DEFAULT_MTU = 1320


def _form_request(method: str, fields: dict[str, str]) -> tuple[int, dict[str, Any]]:
    body = urllib.parse.urlencode(fields).encode("utf-8")
    req = urllib.request.Request(
        KEYS_URL,
        method=method,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "User-Agent": "MossDL/0.3",
        },
        data=body,
    )
    try:
        with route_http.urlopen(req, timeout=20) as resp:
            raw = resp.read()
            return getattr(resp, "status", 200), (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        raw_err = exc.read().decode("utf-8", "replace")
        if exc.code in (401, 403):
            raise RuntimeError("OVPN: Invalid username or password") from None
        if exc.code == 423:
            raise RuntimeError("OVPN: Key changes are temporarily rate-limited; try again in a minute") from None
        if method == "DELETE" and exc.code == 404:
            return 404, {}
        detail = raw_err[:240]
        try:
            parsed = json.loads(raw_err)
            if isinstance(parsed.get("error"), dict) and parsed["error"].get("message"):
                detail = str(parsed["error"]["message"])
            elif isinstance(parsed.get("errors"), dict):
                msgs = [m for v in parsed["errors"].values() for m in (v if isinstance(v, list) else [v])]
                if msgs:
                    detail = "; ".join(str(m) for m in msgs)
        except ValueError:
            pass
        raise RuntimeError(f"OVPN: {detail} (HTTP {exc.code})") from None


def _normalize_cidr(addr: str, default_prefix: int) -> str:
    addr = addr.strip()
    return addr if "/" in addr else f"{addr}/{default_prefix}"


def register(params: dict[str, Any]) -> dict[str, Any]:
    # Support optional 1-conf seed fallback as well as Tier A username/password.
    conf_text = str(params.get("conf_text") or "").strip()
    if conf_text:
        return seed_providers.register_from_seed(PROVIDER_ID, conf_text)

    username = str(params.get("username") or "").strip()
    password = str(params.get("password") or "").strip()
    if not username or not password:
        raise ValueError("OVPN username and password are required")

    private_key, public_key = mullvad.keypair()
    status_code, payload = _form_request("POST", {
        "username": username,
        "password": password,
        "new_key": public_key,
    })
    if status_code not in (200, 201):
        raise RuntimeError(f"OVPN key registration failed (HTTP {status_code})")

    data = payload.get("data") or payload
    ipv4 = data.get("ipv4")
    ipv6 = data.get("ipv6")
    if not ipv4:
        raise RuntimeError("OVPN did not return an IPv4 tunnel address")
    addresses = [_normalize_cidr(str(ipv4), 32)]
    if ipv6:
        addresses.append(_normalize_cidr(str(ipv6), 128))

    return {
        "provider": PROVIDER_ID,
        "username": username,
        "password": password,
        "key_id": data.get("id"),
        "public_key": public_key,
        "device_name": username,
        "private_key": private_key,
        "addresses": addresses,
        "dns": list(DEFAULT_DNS),
        "mtu": DEFAULT_MTU,
    }


def unregister(device: dict[str, Any]) -> None:
    username = device.get("username")
    password = device.get("password")
    pubkey = device.get("public_key")
    if not (username and password and pubkey):
        return
    _form_request("DELETE", {
        "username": str(username),
        "password": str(password),
        "key": str(pubkey),
    })


def fetch_routes(credential_ref: str) -> list[dict[str, Any]]:
    return seed_providers._ovpn_routes(credential_ref)

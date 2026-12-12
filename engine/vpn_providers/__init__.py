"""Unified native VPN provider registry for account-based WireGuard & local daemons."""
from __future__ import annotations

import json
from typing import Any

from .. import mullvad, wg_tunnels
from . import cyberghost, expressvpn, ipvanish, ivpn, nordvpn, ovpn, pia, seed_providers, tailscale, tor, warp

SUPPORTED_ACCOUNT_PROVIDERS = {
    "mullvad", "warp", "ivpn", "nordvpn", "pia", "cyberghost", "ipvanish",
    "airvpn", "surfshark", "ovpn", "windscribe",
}


def register(provider: str, params: dict[str, Any]) -> dict[str, Any]:
    if provider == "mullvad":
        return mullvad.register(str(params.get("account_number") or ""))
    if provider == "warp":
        return warp.register(params)
    if provider == "ivpn":
        return ivpn.register(params)
    if provider == "nordvpn":
        return nordvpn.register(params)
    if provider == "pia":
        return pia.register(params)
    if provider == "cyberghost":
        return cyberghost.register(params)
    if provider == "ipvanish":
        return ipvanish.register(params)
    if provider == "ovpn":
        return ovpn.register(params)
    if provider in seed_providers.SEED_PROVIDERS:
        conf_text = str(params.get("conf_text") or "").strip()
        if not conf_text:
            raise ValueError(f"Paste or drop one {provider.upper()} WireGuard .conf file to unlock all servers")
        return seed_providers.register_from_seed(provider, conf_text)
    raise ValueError(f"native sign-in is not supported for provider {provider!r}")


def unregister(provider: str, device: dict[str, Any]) -> None:
    if provider == "mullvad":
        mullvad.unregister(device)
    elif provider == "warp":
        warp.unregister(device)
    elif provider == "ivpn":
        ivpn.unregister(device)
    elif provider == "nordvpn":
        nordvpn.unregister(device)
    elif provider == "pia":
        pia.unregister(device)
    elif provider == "cyberghost":
        cyberghost.unregister(device)
    elif provider == "ipvanish":
        ipvanish.unregister(device)
    elif provider == "ovpn":
        ovpn.unregister(device)


def fetch_routes(provider: str, device: dict[str, Any], credential_ref: str) -> list[dict[str, Any]]:
    if provider == "mullvad":
        return mullvad.city_routes(mullvad.relay_list(), credential_ref)
    if provider == "warp":
        return warp.routes(device, credential_ref)
    if provider == "ivpn":
        return ivpn.city_routes(ivpn.server_list(), credential_ref)
    if provider == "nordvpn":
        return nordvpn.city_routes(nordvpn.server_list(), credential_ref)
    if provider == "pia":
        return pia.city_routes(pia.server_list(), credential_ref)
    if provider == "cyberghost":
        return cyberghost.fetch_routes(device, credential_ref)
    if provider == "ipvanish":
        return ipvanish.city_routes(ipvanish.server_list(device.get("access_token")), credential_ref)
    if provider == "ovpn":
        return ovpn.fetch_routes(credential_ref)
    if provider in seed_providers.SEED_PROVIDERS:
        return seed_providers.fetch_routes(provider, credential_ref)
    raise ValueError(f"native server list is not supported for provider {provider!r}")


def prepare_tunnel_config(profile: dict[str, Any], secret: str) -> dict[str, Any]:
    """Build transfer-core tunnel config, running just-in-time key exchange when needed."""
    if secret.lstrip().startswith("{"):
        device = json.loads(secret)
        prov = str(device.get("provider") or "")
        pid = str(profile.get("id") or "")
        if prov == "pia" or pid.startswith("wg-pia-"):
            return pia.prepare_tunnel_config(profile, device)
        if prov == "cyberghost" or pid.startswith("wg-cyberghost-"):
            return cyberghost.prepare_tunnel_config(profile, device)
        if prov == "ipvanish" or pid.startswith("wg-ipvanish-"):
            return ipvanish.prepare_tunnel_config(profile, device)
    return wg_tunnels.config_for(secret, profile)


__all__ = [
    "SUPPORTED_ACCOUNT_PROVIDERS",
    "register",
    "unregister",
    "fetch_routes",
    "prepare_tunnel_config",
    "expressvpn",
    "tailscale",
    "tor",
]

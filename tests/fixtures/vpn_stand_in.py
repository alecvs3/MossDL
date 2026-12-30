"""Stands in for the VPN providers' sites and for the programs of ExpressVPN and Tailscale.

`https://host/path` is asked as `<server>/vpn/host/path`. Lists saved from the real sites may be put in the folder
named by MOSSDL_TEST_VPN_LISTS, as `<host>.json`.
"""
import base64
import json
import os
import sys
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from tests.fixtures import installs_stand_in

KEY = base64.b64encode(b"s" * 32).decode()
CONF = f"[Interface]\nPrivateKey={KEY}\nAddress=10.9.0.2/32\n[Peer]\nPublicKey={KEY}\nPresharedKey={KEY}\nEndpoint=h.test:51820\n"

LISTS = {
    "airvpn.org": {"servers": [
        {"country_name": "Sweden", "location": "Uppsala", "ip_v4_in3": "192.0.2.10", "currentload": 60, "health": "ok"},
        {"country_name": "Sweden", "location": "Uppsala", "ip_v4_in1": "192.0.2.11", "currentload": "9", "health": "OK"},
        {"country_name": "Brazil", "location": "São Paulo", "ip_v4_in4": "192.0.2.12", "currentload": 0},
        {"country_name": "Japan", "location": "Tokyo", "ip_v4_in3": "192.0.2.13", "health": "error"}]},
    "api.surfshark.com": [
        {"country": "Albania", "location": "Tirana", "connectionName": "al.test", "pubKey": KEY, "load": 30},
        {"country": "Albania", "location": "Tirana", "connectionName": "al2.test", "pubKey": KEY, "load": 30},
        {"country": "Chad", "location": "", "connectionName": "td.test", "pubKey": KEY}, {"country": "No key", "connectionName": "x.test"}],
    "www.ovpn.com": {"datacenters": [
        {"slug": "malmo", "city": "Malmö", "country_name": "Sweden", "servers": [
            {"ip": "192.0.2.20", "public_key": KEY, "load": 5, "wireguard_ports": [9930]}, {"ip": "192.0.2.21", "public_key": KEY, "load": 2, "online": False}]},
        {"city": "Oslo", "country": "NO", "servers": [{"ip": "192.0.2.22", "public_key": KEY}]}, {"slug": "empty", "servers": []}]},
    "assets.windscribe.com": {"data": [{"name": "US East", "groups": [
        {"city": "Miami", "wg_pubkey": KEY, "nodes": [{}, {"ip3": "192.0.2.30"}]}, {"city": "Miami", "wg_pubkey": KEY, "nodes": [{"ip": "192.0.2.31"}]},
        {"city": "Atlanta", "nodes": [{"ip": "192.0.2.32"}]}]}]},
    "api.mullvad.net": {"locations": {"se-sto": {"country": "Sweden", "city": "Stockholm"}}, "wireguard": {"relays": [
        {"location": "se-sto", "active": True, "weight": 1, "public_key": KEY, "ipv4_addr_in": "192.0.2.40"},
        {"location": "se-sto", "active": True, "weight": 9, "public_key": KEY, "ipv4_addr_in": "192.0.2.41"},
        {"location": "xx-yyy", "active": True, "public_key": KEY, "ipv4_addr_in": "192.0.2.42"}, {"location": "ch-zrh", "active": False}]}},
    "api.ivpn.net": {"wireguard": [
        {"country_code": "SE", "country": "Sweden", "city": "Stockholm", "hosts": [{"host": "192.0.2.50", "public_key": KEY, "load": 80.5}, {"host": "192.0.2.51", "public_key": KEY, "load": 15}]},
        {"country_code": "US", "city": "New York, NY", "hosts": [{"host": "192.0.2.52", "public_key": KEY, "load": 0}]}, {"country_code": "DE", "city": "none", "hosts": []}]},
    "serverlist.piaservers.net": {"regions": [
        {"id": "US_NYC", "name": "US New York", "servers": {"wg": [{"ip": "192.0.2.60", "cn": "nyc401"}]}}, {"id": "off", "offline": True, "servers": {"wg": [{"ip": "1", "cn": "x"}]}}]},
    "api.nordvpn.com": [
        {"status": "online", "station": f"192.0.2.{70 + i}", "load": load, "locations": [{"country": {"name": "United States", "city": {"name": "New York"}}}],
         "technologies": [{"identifier": "wireguard_udp", "metadata": [{"name": "public_key", "value": KEY}]}]} for i, load in enumerate((60, 12, 12))],
}
IPVANISH = {"servers": [
    {"name": f"nyc-a0{i}.test", "ip_address": f"192.0.2.8{i}", "country": "United States", "city": "New York", "capacity": load, "maintenance": away}
    for i, (load, away) in enumerate(((70, False), (18, None), (5, True)))]}


def saved(host):
    folder = os.environ.get("MOSSDL_TEST_VPN_LISTS")
    path = Path(folder or ".") / f"{host}.json"
    return json.loads(path.read_text(encoding="utf-8")) if folder and path.is_file() else LISTS[host]


def answer(method, path, headers, body):
    """(status, answer) for a request; a wrong password is "wrong" everywhere."""
    url = urlsplit("https://" + path)
    host, place, query = url.hostname, url.path, parse_qs(url.query)
    if host == "2captcha.com":
        return 200, {"status": 1, "request": "1.25"}
    if host in {"api.anti-captcha.com", "api.capmonster.cloud"}:
        wrong = json.loads(body)["clientKey"] == "wrong"
        return (403, {"errorId": 1, "errorCode": "ERROR_KEY_DOES_NOT_EXIST"}) if wrong else (200, {"errorId": 0, "balance": 3.5})
    if host in installs_stand_in.HOSTS:
        return installs_stand_in.answer(host, place, headers)
    asked = json.loads(body) if body.startswith(b"{") else {k: v[0] for k, v in parse_qs(body.decode()).items()}
    signed = headers.get("Authorization", "")
    if host == "api.mullvad.net" and place == "/auth/v1/token":
        return (200, {"access_token": "t"}) if asked["account_number"][0] == "1" else (400, {"error": "Bad account number"})
    if host == "api.mullvad.net" and place.startswith("/accounts"):
        assert signed == "Bearer t"
        return (200, {"id": "d", "name": "brave otter", "ipv4_address": "10.64.1.2/32", "ipv6_address": "fc00::2/128"}) if method == "POST" else (404, {"error": "gone"})
    if host == "api.ivpn.net" and place == "/v4/session/new":
        if asked["account_id"] == "wrong":
            return 200, {"status": 401, "message": "Account not found"}
        return 200, {"status": 200, "token": "t", "device_name": asked.get("confirmation"), "wireguard": {"ip_address": "172.16.1.2"}}
    if host == "api.nordvpn.com" and "credentials" in place:
        wrong = base64.b64decode(signed.removeprefix("Basic ")).decode() == "token:wrong"
        return (401, {}) if wrong else (200, {"nordlynx_private_key": KEY})
    if host == "www.privateinternetaccess.com":
        return (401, {}) if asked["password"] == "wrong" else (200, {"token": "t"})
    if place == "/addKey":
        return 200, {"status": "OK", "peer_ip": "10.5.1.2", "server_key": KEY, "server_port": 1337, "dns_servers": ["10.0.0.243"], "asked": query}
    if host == "api.cloudflareclient.com":
        return 200, {"id": "d", "token": "t", "config": {"client_id": "ChssAA==", "interface": {"addresses": {"v4": "172.16.0.2", "v6": "2606::2"}},
                                                          "peers": [{"public_key": KEY, "endpoint": {"v4": "192.0.2.90"}}]}}
    if host == "api.ipvanish.com":
        if place.endswith("/login"):
            return (401, {}) if asked.get("password") == "wrong" else (200, {"access_token": "t2" if "refresh_token" in asked else "t", "refresh_token": "r", "email": "me@h.test"})
        if place.endswith("/wireguard"):
            return 200, {"config": {"Interface": {"Address": "172.20.0.2/32", "DNS": "198.18.0.1"}, "Peer": {"PublicKey": KEY, "Endpoint": "192.0.2.81:51820"}}}
        return 200, IPVANISH
    if host == "www.ovpn.com" and place == "/v4/api/keys":
        if asked["password"] == "wrong":
            return 422, {"errors": {"username": ["Not found"], "password": "Too short"}}
        return 201, {"data": {"id": "k", "ipv4": "172.16.10.2", "ipv6": "fd00::2"}}
    if host == "v2-api.cyberghostvpn.com":
        if place.endswith("/jwt"):
            return (401, {"errorMessage": "Wrong password"}) if asked["password"] == "wrong" else (200, {"jwt": "j"})
        if place.endswith("/my/account"):
            return 200, {"id": 7, "activeProduct": {"plan": {"id": 3}}, "location": {"latitude": 1.5, "longitude": 2}}
        if "/my/devices" in place:
            return 200, {"id": 5, "name": "this one", "token": "t", "secret": "s"}
        if place.endswith("/filters/73"):
            return 200, [{"countryCode": "se", "name": "Sweden"}, {"countryCode": "XX", "name": "Broken"}, {"name": "No code"}]
        if query["filter_country"] == ["XX"]:
            return 500, {}
        return 200, {"items": [{"name": "sto-1", "city": "Stockholm", "totalusers": 50, "Max_Users": 100}, {"name": "sto-2", "city": "Stockholm", "totalusers": 5}, {"name": "x"}]}
    return 200, saved(host)


def text_of(path, told):
    return json.dumps(told, ensure_ascii=False) + ("\n\nsignature" if "piaservers" in path else "")


ON = "Connected to usa-new-york\n\nProtocol in use: LightwayUdp\nNetwork Lock: enabled\nSplit Tunnel: disabled\n"
OFF = "Disconnected\n\nLocation: Smart (canada-vancouver)\n"
NODES = {"BackendState": "Running", "ExitNodeStatus": {"ID": "1", "Online": True, "TailscaleIPs": ["100.64.0.1"]}, "Peer": {
    "a": {"ID": "2", "HostName": "b", "ExitNodeOption": True, "Online": True, "TailscaleIPs": ["100.64.0.2"], "Location": {"Country": "Sweden", "City": "Malmo"}},
    "b": {"ID": "1", "DNSName": "a.mullvad.ts.net.", "ExitNodeOption": True, "Online": True}, "c": {"ID": "3", "HostName": "not one"}}}


def programs(folder: Path) -> Path:
    """The programs answer from files next to them; connecting swaps the state."""
    folder.mkdir()
    for name, text in {"expressvpnctl-status": OFF, "after-connect": ON, "after-disconnect": OFF, "expressvpnctl-regions": "smart\nusa-new-york\nindia-(via-uk)\n",
                       "expressvpnctl-pubip": "192.0.2.9\n", "expressvpnctl-vpnip": "Unknown\n", "expressvpnctl-smart": "canada-vancouver\n",
                       "expressvpnctl-connectionstate": "Connected\n", "tailscale-status": json.dumps(NODES)}.items():
        (folder / name).write_text(text, encoding="utf-8", newline="\n")
    for name in ("expressvpnctl", "tailscale"):
        if sys.platform == "win32":
            (folder / f"{name}.cmd").write_text(
                f'@echo off\r\nset w=%1\r\nif "%1"=="-t" set w=%3\r\nif "%w%"=="get" set w=%4\r\nif exist "%~dp0after-%w%" copy /y "%~dp0after-%w%" "%~dp0{name}-status" >nul\r\n'
                f'if exist "%~dp0{name}-%w%" type "%~dp0{name}-%w%"\r\nexit /b 0\r\n', encoding="ascii", newline="")
        else:
            (folder / name).write_text(
                f'#!/bin/sh\nd=$(dirname "$0")\nw=$1\n[ "$1" = -t ] && w=$3\n[ "$w" = get ] && w=$4\n[ -f "$d/after-$w" ] && cp "$d/after-$w" "$d/{name}-status"\n'
                f'[ -f "$d/{name}-$w" ] && cat "$d/{name}-$w"\nexit 0\n', encoding="ascii")
            (folder / name).chmod(0o755)
    return folder


def for_python(folder: Path, web: str) -> ExitStack:
    """The Python engine asks the stand-ins instead of the real sites and programs."""
    from engine import route_http
    from engine.vpn_providers import expressvpn, tailscale
    program = lambda name: str(folder / (f"{name}.cmd" if sys.platform == "win32" else name))  # noqa: E731
    real = route_http.urlopen

    def urlopen(request, timeout, **more):
        if not isinstance(request, str) and request.full_url.startswith("https://"):
            request.full_url = f"{web}/vpn/{request.full_url.removeprefix('https://')}"
        return real(request, timeout, **more)

    stack = ExitStack()
    for change in (patch.object(expressvpn, "find_cli", lambda: program("expressvpnctl")), patch.object(tailscale, "_find_tailscale", lambda: program("tailscale")),
                   patch.object(route_http, "urlopen", urlopen), patch.dict(sys.modules, {"curl_cffi": None})):
        stack.enter_context(change)
    return stack


def calls(web: str):
    """After the routes of the other calls are gone: a check of all routes must not reach a real server."""
    yield "expressvpn_status", {}
    yield "vpn_apps_state", {}
    yield "vpn_detect_adapters", {"force": True}
    yield "expressvpn_login", {"activation_code": " "}
    yield "expressvpn_login", {"activation_code": "AB CD"}
    yield "expressvpn_connect", {"region": "usa-new-york"}
    yield "expressvpn_disconnect", {}
    yield "expressvpn_logout", {}
    yield "tailscale_status", {}
    yield "tailscale_set_exit_node", {"node": "100.64.0.2"}
    yield "tor_detect", {}
    for route in ("sys-expressvpn-atlantis", "sys-expressvpn-expressvpn-usa-new-york"):
        yield "route_save", {"id": route, "kind": "system_vpn", "region": "ExpressVPN · Somewhere", "healthcheck_url": f"{web}/ip.json"}
        yield "vpn_connect", {"profile_id": route}
        yield "vpn_status", {}
    yield "expressvpn_status", {}
    yield "vpn_disconnect", {}
    yield "expressvpn_status", {}
    yield "vpn_connect", {"profile_id": "never"}
    yield "vpn_connect", {}
    for route in ("sys-expressvpn-atlantis", "sys-expressvpn-expressvpn-usa-new-york"):
        yield "route_delete", {"profile_id": route}
    # Several ways out, each seen from its own address.
    yield "route_save", {"id": "direct", "kind": "direct", "healthcheck_url": f"{web}/ip.json"}
    for name, address, region in (("one", 11, "Sweden · Malmo"), ("two", 12, "Sweden · Uppsala"), ("three", 13, "Japan · Tokyo"), ("twin", 13, "Chad")):
        yield "route_save", {"id": name, "kind": "http_proxy", "endpoint": web, "region": region, "healthcheck_url": f"http://from-{address}.test/ip"}
    yield "route_save", {"id": "off", "kind": "http_proxy", "endpoint": web, "enabled": False}
    yield "route_save", {"id": "tor-nobody", "kind": "socks5", "endpoint": "socks5://127.0.0.1:9"}
    yield "tor_rotate_circuit", {"profile_id": "tor-nobody"}
    yield "tor_rotate_circuit", {"profile_id": "never"}
    yield "route_delete", {"profile_id": "tor-nobody"}
    yield "route_list_active_pool", {}
    yield "vpn_connect", {"profile_id": "one"}
    for _ in range(4):
        yield "route_next_healthy", {}
        yield "vpn_status", {}
    yield "route_next_healthy", {"current": "one", "activate": False}
    yield "route_next_healthy", {"current": "one", "include_proxies": False, "allow_direct": False}
    yield "vpn_status", {}
    yield "vpn_disconnect", {}
    for change in ({"routes": {"activeLocation": "two"}}, {"routes": {"routeType": "HTTP Proxy"}}, {"routes": {"routeType": "SOCKS5"}}, {"routes": {"activeLocation": "never"}},
                   {"routes": {"activeLocation": "direct"}}, {"network": {"proxy": True, "proxyAddr": "nowhere"}},
                   {"network": {"proxy": True, "proxyAddr": web.removeprefix("http://")}}, {"network": {"proxy": False}}):
        yield "ui_settings_update", {"settings": change}
        yield "ui_settings_get", {}
        yield "vpn_status", {}
    for name in ("one", "two", "three", "twin", "off", "settings-proxy"):
        yield "route_delete", {"profile_id": name}
    account = {"username": "me", "password": "right"}
    for provider, good in {"mullvad": {"account_number": "1234 5678 9012 3456"}, "ivpn": {"account_number": "i-1", "totp": "123456"}, "nordvpn": {"access_token": "t"},
                           "pia": account, "cyberghost": account, "ipvanish": account, "ovpn": account, "warp": {}, "airvpn": {"conf_text": CONF},
                           "surfshark": {"conf_text": CONF}, "windscribe": {"conf_text": CONF}}.items():
        yield "provider_account_refresh", {"provider": provider}
        if provider != "warp":
            yield "provider_account_login", {"provider": provider}
            yield "provider_account_login", {"provider": provider, "username": "me", "password": "wrong", "account_number": "wrong", "access_token": "wrong", "conf_text": ""}
        yield "provider_account_login", {"provider": provider, **good}
        yield "route_list", {}
        yield "provider_account_refresh", {"provider": provider}
        yield "provider_account_login", {"provider": provider, **good}
        yield "provider_account_logout", {"provider": provider}
        yield "route_list", {}
    yield "provider_account_login", {"provider": "mullvad", "account_number": "0000 0000 0000 0000"}
    yield "provider_account_login", {"provider": "windscribe", "conf_text": CONF.replace("PresharedKey", "Other")}
    yield "provider_account_login", {"provider": "nobody"}

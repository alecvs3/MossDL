"""Connections against a WireGuard peer that runs on this computer (the app's own userspace tunnel, no Windows VPN):
tunnel state, the providers list, search, sort, keys, copy, skip, Undo, the default connection and Next best.
Tor and the adapter scan only list. Sign-in forms refuse a wrong entry, so no provider is asked."""

import base64
import json
import os
import subprocess

from verify_gpui_ui import REPO_ROOT

from .session import Live


def key() -> str:
    return base64.b64encode(os.urandom(32)).decode()


def made_up(port: int) -> str:
    return (f"[Interface]\nPrivateKey = {key()}\nAddress = 10.2.0.2/32\n\n"
            f"[Peer]\nPublicKey = {key()}\nAllowedIPs = 0.0.0.0/0\nEndpoint = 127.0.0.1:{port}\n")


def check(live: Live) -> None:
    exe = REPO_ROOT / "src-tauri" / "target" / "debug" / "wg-test-peer.exe"
    peer = subprocess.Popen([str(exe)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        use(live, json.loads(peer.stdout.readline())["conf"])
    finally:
        peer.stdin.close()
        peer.wait(timeout=10)


def use(live: Live, conf: str) -> None:
    wait = live.wait

    def routes() -> dict[str, dict]:
        found = [json.loads(row["config_json"]) for row in live.rows("SELECT config_json FROM route_profiles")]
        return {route["region"]: route for route in found if route["kind"] == "wireguard"}

    def add(name: str, text: str) -> None:
        live.click("vpn-import")
        live.fill("conf-text", text)
        live.send("wait 700")
        live.fill("conf-location", name)
        live.click("conf-import")
        wait(f"{name} is saved", lambda: name in routes(), settle=True)

    live.ready()
    live.go("routes")
    add("Zurich", conf)
    add("Athens", made_up(9))

    # The tunnel to the local peer: handshake, traffic and exit address. Written while the app runs, because a
    # check keeps the keys in memory and a restart would lose them.
    from engine.db import TaskStore

    store = TaskStore(live.folder / "downloads.sqlite3")
    for route in store.list_route_profiles():
        if route.get("region") == "Zurich":
            store.save_route_profile({**route, "healthcheck_url": "http://test.internal/small"})
    store.db.close()
    live.send("wait 2000")
    ids = {name: route["id"] for name, route in routes().items()}
    zurich, athens = f'route-loc-{ids["Zurich"]}', f'route-loc-{ids["Athens"]}'
    if not live.shown(f'id:"{zurich}"'):
        live.click("vpn-prov-custom")
    wait("both locations are listed", lambda: live.shown(f'id:"{zurich}"') and live.shown(f'id:"{athens}"'))

    def menu(row: str, item: str) -> None:
        live.click(row, "right")
        live.click(item)

    menu(zurich, "rm-check")
    wait("the tunnel is checked", lambda: "Checking" not in live.label(zurich) and "Not checked" not in live.label(zurich), 30, settle=True)
    print("   ", live.label(zurich), flush=True)
    live.shot("1_tunnel")

    # Order by name, both ways.
    top = lambda: "Athens" if live.find(f'id:"{athens}"')[0]["bounds"]["y"] < live.find(f'id:"{zurich}"')[0]["bounds"]["y"] else "Zurich"
    assert top() == "Athens", "locations are not ordered by name"
    live.shot("2_before_sort")
    live.click("colhdr-routes-name")
    live.send("frame 3")
    assert top() == "Zurich", "a click on the header did not turn the order"
    print("ok  sorted by name, then the other way", flush=True)

    # Keys: arrows move, Delete removes, Undo keeps.
    live.click(zurich)
    live.send("key down")
    live.send("frame 2")
    assert live.find(f'id:"{athens}"')[0]["selected"], "Down did not move to the next location"
    live.send("key delete")
    live.send("frame 2")
    live.shot("3_removed")
    live.click("route-undo")
    live.send("wait 7000")
    assert set(routes()) == {"Zurich", "Athens"}, "Undo keeps the location"
    print("ok  arrows, Delete and Undo", flush=True)

    live.clipboard.write_text("", encoding="utf-8")
    menu(athens, "rm-copy")
    wait("its address is copied", lambda: live.clipboard.read_text(encoding="utf-8") == "127.0.0.1:9")
    menu(athens, "rm-skip")
    wait("it is skipped when switching", lambda: routes()["Athens"]["enabled"] is False, settle=True)
    live.shot("4_skipped")

    # Search among the providers.
    live.fill("vpn-search", "mull")
    wait("only the match stays", lambda: live.shown('id:"vpn-prov-mullvad"') and not live.shown('id:"vpn-prov-ivpn"'))
    live.send("key ctrl-a")
    live.send("key backspace")
    wait("all are back", lambda: live.shown('id:"vpn-prov-ivpn"'))

    # A wrong entry is refused: nothing is sent.
    live.click("vpn-prov-mullvad")
    live.fill("sign-in-first", "123")
    live.send("key enter")
    live.click("sign-in")
    live.send("wait 1500")
    live.shot("5_sign_in")
    assert not live.shown('id:"sign-in-error"'), "a wrong entry was sent"
    assert not (live.guard_log.exists() and "mullvad" in live.guard_log.read_text(encoding="utf-8"))
    print("ok  a wrong account number is not sent", flush=True)

    # Tor and the Windows adapters are only listed.
    live.send('scroll id:"routes-provider-list" 0 -4000')
    live.send("frame 2")
    live.click("vpn-prov-tor")
    live.click("tor-detect")
    wait("Tor was looked for", lambda: live.label("tor-detect") not in ("Detecting…",), settle=True)
    live.shot("6_tor")
    live.click("vpn-import")
    live.send('scroll id:"routes-setup" 0 -4000')
    live.send("frame 2")
    live.click("adapters-scan")
    live.send("wait 6000")
    live.send('scroll id:"routes-setup" 0 -4000')
    live.send("frame 2")
    live.shot("7_adapters")

    # The default connection for new downloads.
    live.click("rtab-settings")
    live.click("route-new-downloads")
    live.click(f'rs-{ids["Zurich"]}')
    wait("new downloads use Zurich", lambda: live.setting("active_route_profile") == ids["Zurich"]
         or live.setting("ui_settings")["routes"].get("activeLocation") == ids["Zurich"], settle=True)
    live.shot("8_default")
    live.click("route-new-downloads")
    live.click("rs-direct")
    wait("direct again", lambda: live.setting("ui_settings")["routes"].get("activeLocation") in ("direct", "auto", ""), settle=True)

    # Next best goes to the one other healthy connection, the local tunnel.
    live.click("rtab-connections")
    live.click("vpn-prov-custom")
    if live.shown('id:"setup-back"'):
        live.click("setup-back")
    live.click("route-next-best")
    wait("Next best picks the tunnel", lambda: live.setting("active_route_profile") == ids["Zurich"], 30, settle=True)
    live.shot("9_next_best")
    live.click("route-check-now")
    wait("the check ends", lambda: "Tunnel up" in live.label(zurich), 30, settle=True)
    live.shot("10_tunnel_state")
    live.click("route-disconnect")
    wait("downloads go direct", lambda: live.setting("active_route_profile", "direct") == "direct", settle=True)

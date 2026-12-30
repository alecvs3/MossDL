"""Connections: paste proxies, check them, use one, turn one off, remove with Undo; save a pasted WireGuard file.
This computer plays the proxy and the site that says what address it sees. The tunnel leads to a closed port here."""

import base64
import json
import os

from .server import Files
from .session import Live

SEEN = "198.51.100.7"


class Handler(Files):
    """Also a proxy that answers the two address questions itself and passes nothing on."""

    asked: list[str] = []

    def reply(self, body: bool) -> None:
        if self.path in ("http://httpbin.org/ip", "http://address.test/ip"):
            self.asked.append(self.path)
            return self.send(json.dumps({"origin": SEEN, "ip": SEEN}).encode(), "application/json", body)
        if self.path == "/ip":
            return self.send(b'{"ip": "127.0.0.1"}', "application/json", body)
        super().reply(body)


def ask_locally(live: Live) -> None:
    """The address check of a used proxy goes to a site that only the proxy above knows."""
    from engine.db import TaskStore

    live.ui.close()
    store = TaskStore(live.folder / "downloads.sqlite3")
    for route in store.list_route_profiles():
        store.save_route_profile({**route, "healthcheck_url": "http://address.test/ip" if route["id"] != "direct" else f"{live.base}/ip"})
    store.db.close()
    live.open()


def key() -> str:
    return base64.b64encode(os.urandom(32)).decode()


def check(live: Live) -> None:
    wait = live.wait

    def routes(kind: str) -> dict[str, dict]:
        found = [json.loads(row["config_json"]) for row in live.rows("SELECT config_json FROM route_profiles")]
        return {route["endpoint"]: route for route in found if route["kind"] == kind}

    live.ready()
    live.go("routes")
    live.shot("1_start")

    # Proxies
    live.click("rtab-proxies")
    live.click("proxy-add")
    works, broken = live.base, "http://127.0.0.1:9"
    live.fill("proxy-text", f"{works}\n{broken}")
    live.send("wait 400")
    live.shot("2_paste")
    live.click("proxy-import")
    wait("both proxies are saved", lambda: len(routes("http_proxy")) == 2, settle=True)
    live.click("proxy-check-all")
    wait("the working proxy was asked", lambda: Handler.asked)
    live.send("wait 6000")
    live.shot("3_checked")
    ids = {address: route["id"] for address, route in routes("http_proxy").items()}
    print(ids)
    live.click(f"proxy-on-{ids[broken]}")
    wait("the broken proxy is off", lambda: not routes("http_proxy")[broken]["enabled"])

    # Use it for downloads, then go back to the normal connection
    ask_locally(live)
    live.ready()
    live.go("routes")
    live.click("rtab-proxies")

    def menu(address: str, item: str) -> None:
        live.click(f"proxy-row-{ids[address]}", "right")
        live.click(item)

    def used() -> object:
        return live.setting("active_route_profile", "direct")

    menu(works, "rm-use")
    wait("the proxy is used", lambda: used() == ids[works])
    wait("its address was asked", lambda: "http://address.test/ip" in Handler.asked, settle=True)
    live.shot("6_used")
    live.click("rtab-connections")
    live.click("route-disconnect")
    wait("downloads go direct again", lambda: used() == "direct", settle=True)

    live.click("rtab-proxies")
    menu(broken, "rm-remove")
    live.click("route-undo")
    live.send("wait 7000")
    assert len(routes("http_proxy")) == 2, "Undo keeps the proxy"
    menu(broken, "rm-remove")
    wait("the proxy is removed", lambda: broken not in routes("http_proxy"))

    # A WireGuard file with made-up keys
    live.click("rtab-connections")
    live.click("vpn-import")
    live.fill("conf-text", f"[Interface]\nPrivateKey = {key()}\nAddress = 10.2.0.2/32\n\n"
                           f"[Peer]\nPublicKey = {key()}\nAllowedIPs = 0.0.0.0/0\nEndpoint = 127.0.0.1:9\n")
    live.send("wait 1000")
    live.shot("4_conf")
    live.click("conf-import")
    wait("the location is saved", lambda: routes("wireguard"), settle=True)
    live.send("wait 9000")  # its check runs into the closed port
    live.shot("5_location")

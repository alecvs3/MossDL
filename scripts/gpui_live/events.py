"""News from the engine: a chosen VPN that is off, and links sent by Click'N'Load."""

import json
import sys

from verify_gpui_ui import REPO_ROOT

from .session import Live

ROUTE = "sys-nosuchvpn"


def check(live: Live) -> None:
    def unconfirmed() -> list[str]:
        return [row["event_type"] for row in live.rows("SELECT event_type FROM event_outbox WHERE published_at IS NULL")]

    live.ready()
    live.ui.close()
    sys.path.insert(0, str(REPO_ROOT))
    from engine.db import TaskStore

    # A VPN this computer does not have, so nothing connects.
    store = TaskStore(live.folder / "downloads.sqlite3")
    store.save_route_profile({"id": ROUTE, "kind": "system_vpn", "region": "NoSuchVPN · Oslo", "enabled": True,
                              "healthcheck_url": f"{live.base}/ip"})
    settings = store.get_setting("ui_settings", {})
    store.set_setting("ui_settings", {**settings, "routes": {"allowDirectFallback": True, "activeLocation": ROUTE}})
    # The engine says this when another program sends links; the window was closed at the time.
    with store.db:
        store.db.execute("INSERT INTO event_outbox(event_type, payload_json, created_at) VALUES ('CnlBatchReceived', ?, 0)",
                         (json.dumps({"count": 3}),))
    store.db.close()
    live.open()

    live.wait("links that arrived while the window was closed are told", lambda: live.label("toast-pill") == "Click'N'Load links captured: 3")
    live.shot("1_links")
    live.click("toast-action-0")
    live.wait("its button opens Explore", lambda: live.shown('id:"explore-address"'))
    live.go("downloads")
    live.add("alpha.bin")
    live.wait("the VPN is reported off", lambda: live.rows("SELECT 1 FROM event_outbox WHERE event_type='VpnOffUsingDirect'"), 30)
    live.wait("the window shows it", lambda: live.label("toast-pill").startswith("NoSuchVPN is off"), 5)
    live.send("frame 3")
    live.shot("2_vpn_off")
    live.wait("the download goes on without the VPN", live.state("alpha.bin", "completed"), 30)
    live.wait("everything is confirmed", lambda: unconfirmed() == [], 10)

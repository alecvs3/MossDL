"""Rows that wait for the user: open the page in the browser or in Explore, try again, and the notice for a paused one."""

import os
import sys

from verify_gpui_ui import REPO_ROOT

from .server import Files
from .session import Live

WHY = "The server stopped answering"


class Handler(Files):
    pages = {"/members": '<!doctype html><title>Get it</title><a href="/files/found.zip">found.zip</a>'}


def check(live: Live) -> None:
    wait, click, shown = live.wait, live.click, live.shown
    log = live.folder / "opened.txt"
    os.environ["MOSSDL_DRIVER_OPENED"] = str(log)
    live.restart()
    live.ready()
    page = f"{live.base}/members"
    for name in ("slow/hand.bin", "slow/held.bin"):
        live.add(name)
    wait("both run", lambda: len(live.tasks()) == 2 and all(t["state"] == "downloading" for t in live.tasks().values()), 30, settle=True)
    for name in ("hand.bin", "held.bin"):
        live.send(f'click id:"row-{live.tasks()[name]["id"]}" right')
        live.send("frame 2")
        click("ctx-pause")
    wait("both paused", lambda: all(t["state"] == "paused" for t in live.tasks().values()), settle=True)

    sys.path.insert(0, str(REPO_ROOT))
    from engine.db import TaskStore

    # A site's plugin stops a download this way; none of them can be run against this computer.
    live.ui.close()
    store = TaskStore(live.folder / "downloads.sqlite3")
    for task in store.list():
        if task.source_url.endswith("hand.bin"):
            task.state, task.user_action = "needs_user", "browser_handoff"
            task.user_challenge = {"url": page, "can_show_page": True, "reason": "its check could not be passed"}
            task.error = "This host opens a page, not the file. Open it in Explore to continue"
        else:
            task.paused_reason = WHY
        store.save(task)
    store.db.close()
    live.open()
    live.ready()
    ids = {name: task["id"] for name, task in live.tasks().items()}
    row = f'row-{ids["hand.bin"]}'

    def menu(name: str, entry: str) -> None:
        live.send(f'click id:"row-{ids[name]}" right')
        live.send("frame 2")
        click(entry)

    live.send(f'move id:"{row}"')
    live.send("frame 2")
    live.shot("1_stuck")
    click(f"browser-{row}")
    wait("the row opens the page in the browser", lambda: log.exists() and f"browse {page}" in log.read_text(encoding="utf-8"))
    log.unlink()

    menu("hand.bin", "ctx-details")
    live.send("frame 30")
    live.shot("2_notice")
    assert shown('id:"sheet-explore"') and shown('id:"sheet-browser"') and shown('id:"sheet-retry"')
    click("sheet-browser")
    wait("the notice opens it too", lambda: log.exists() and f"browse {page}" in log.read_text(encoding="utf-8"))
    click("sheet-explore")
    wait("Open in Explore looks the page up", lambda: any("found.zip" in (r["label"] or "") for r in live.find("role:treeitem")), 45)
    live.shot("3_explore")
    live.go("downloads")

    menu("held.bin", "ctx-details")
    live.send("frame 30")
    live.shot("4_paused_notice")
    click("sheet-resume")
    wait("the notice's Resume goes on", lambda: live.tasks()["held.bin"]["state"] in ("downloading", "completed"), 30)
    click("sheet-close")

    tries = live.tasks()["hand.bin"]["revision"]
    live.send(f'move id:"{row}"')
    live.send("frame 2")
    click(f"retry-{row}")
    wait("the row's Retry downloads it", lambda: live.tasks()["hand.bin"]["revision"] > tries and live.tasks()["hand.bin"]["state"] in ("downloading", "completed"), 30)

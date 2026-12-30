"""A damaged database is rescued and said so; a login shared by the browser is told; links that came from
Click'N'Load and the browser are listed in Explore; and F10 and the arrows move through menus and tabs."""

import json
import sqlite3
from contextlib import closing

from .session import Live

LINKS = ("clicknload", "from-cnl.bin"), ("browser_extension", "from-browser.bin")


def damage(database: str, table: str) -> None:
    """Overwrites the first page of one table, as a failing disk would."""
    with closing(sqlite3.connect(database)) as db:
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        size = db.execute("PRAGMA page_size").fetchone()[0]
        page = db.execute("SELECT rootpage FROM sqlite_master WHERE name=?", (table,)).fetchone()[0]
    with open(database, "r+b") as file:
        file.seek((page - 1) * size)
        file.write(b"\xff" * size)


def check(live: Live) -> None:
    wait = live.wait
    send = lambda command: live.send(command)  # a new one after every live.open
    database = live.folder / "downloads.sqlite3"

    def toast(words: str) -> bool:
        return any(words in (found["label"] or "") for found in live.find('id:"toast-pill"'))

    live.ready()
    live.ui.close()
    damage(str(database), "download_history")
    live.open()
    wait("the rescue is told", lambda: toast("was damaged"), 30)
    print("   ", live.label("toast-pill"), flush=True)
    live.shot("1_rescued")
    assert list(live.folder.glob("downloads.damaged-*.sqlite3")), "the damaged file is not kept"

    # What the engine stored while the window was closed.
    live.ready()
    live.ui.close()
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("INSERT INTO event_outbox(event_type, payload_json, created_at) VALUES ('BrowserSessionSynced', ?, 0)",
                   (json.dumps({"domain": "example.test", "cookie_count": 4}),))
        for n, (source, name) in enumerate(LINKS):
            db.execute("INSERT INTO link_grabber (id, url, normalized_url, source, source_context, state, title, selected, created_at, updated_at)"
                       " VALUES (?1, ?2, ?2, ?3, NULL, 'pending', NULL, 1, ?4, ?4)", (f"seeded-{n}", f"{live.base}/{name}", source, n + 1.0))
    live.open()
    wait("the shared login is told", lambda: toast("example.test: 4"), 30)
    print("   ", live.label("toast-pill"), flush=True)
    live.shot("2_login")

    live.ready()
    live.go("explore")
    wait("the links from outside are listed", lambda: all(any(name in (e["label"] or "") for e in live.find("role:treeitem")) or
                                                          any(name in (e["label"] or "") for e in live.find("role:row")) for _, name in LINKS),
         30, settle=True)
    live.shot("3_explore")

    # F10 opens the menu bar, arrows go along it, Escape closes it.
    live.go("downloads")
    menus = lambda: [e["path"][-1] for e in live.find("role:menu")]
    send("key f10")
    wait("F10 opens a menu", menus)
    first = {e["path"][-1] for e in live.find("role:menuitem")}
    send("key right")
    send("frame 3")
    assert {e["path"][-1] for e in live.find("role:menuitem")} != first, "Right did not open the next menu"
    live.shot("4_menu")
    send("key escape")
    wait("Escape closes it", lambda: not menus())

    # On a row of tabs, the arrows go to the next one. Tab goes from part to part until it stands there.
    def arrows_move(page: str, prefix: str, tabs: tuple, forward: str, back: str) -> None:
        live.go(page)
        chosen = lambda: next(tab for tab in tabs if live.find(f'id:"{prefix}-{tab}"')[0]["selected"])
        start = chosen()
        for _ in range(60):
            send("key tab")
            send(f"key {forward}")
            send("frame 2")
            if chosen() != start:
                break
        assert chosen() != start, f"the arrows never reach the tabs of {page}"
        here = chosen()
        send(f"key {back}")
        send("frame 2")
        assert chosen() == start, f"{back} went from {here} to {chosen()}"
        print(f"ok  arrows move along the tabs of {page}", flush=True)

    arrows_move("captchas", "captab", ("waiting", "history", "shortlinks", "solvers"), "right", "left")
    arrows_move("settings", "stab", ("general", "media", "network", "appearance", "notifications", "captcha", "shortcuts", "routes", "accounts", "plugins"), "down", "up")
    live.shot("5_tabs")

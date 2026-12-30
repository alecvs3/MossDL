"""A host refuses a download: the same file from another host, and one download as the backup of another.

This computer answers to two names, so they stand for two hosts."""

import sys

from verify_gpui_ui import REPO_ROOT

from .server import BODY, Files
from .session import Live


class Handler(Files):
    def reply(self, body: bool) -> None:
        if self.path.startswith("/locked/") and self.headers["Host"].startswith("127."):
            return self.send_error(401)
        super().reply(body)


def seed(live: Live, change) -> None:
    """Writes what Explore would have found, while the window is closed."""
    sys.path.insert(0, str(REPO_ROOT))
    from engine.db import TaskStore

    live.ui.close()
    store = TaskStore(live.folder / "downloads.sqlite3")
    for task in store.list():
        change(task)
        store.save(task)
    store.db.close()
    live.open()


def check(live: Live) -> None:
    wait, click, shown = live.wait, live.click, live.shown
    other = live.base.replace("127.0.0.1", "localhost")

    def row(name: str) -> str:
        return f'row-{live.tasks()[name]["id"]}'

    def menu(name: str) -> None:
        live.send(f'click id:"{row(name)}" right')
        live.send("frame 2")

    def mirrors(task) -> None:
        name = task.source_url.rsplit("/", 1)[-1]
        task.alternate_urls = [{"url": f"{other}/locked/{name}"}]

    live.ready()
    live.add("locked/one.bin")
    live.add("locked/two.bin")
    wait("both are refused", lambda: all(live.tasks()[n]["state"] == "failed" for n in ("one.bin", "two.bin")), 45, settle=True)
    seed(live, mirrors)
    live.ready()
    # The engine works out the offer when the state changes.
    for name in ("one.bin", "two.bin"):
        menu(name)
        click("ctx-retry")
    wait("the engine offers the other host", lambda: all("other_hosts" in (live.tasks()[n]["user_challenge_json"] or "") and live.tasks()[n]["state"] == "failed" for n in ("one.bin", "two.bin")), 45, settle=True)
    menu("one.bin")
    live.shot("1_menu")
    assert "localhost" in live.label("ctx-usehost0"), live.label("ctx-usehost0")
    click("ctx-usehost0")
    wait("the menu's switch brings the file from the other host", live.state("one.bin", "completed"), 45, settle=True)
    assert "//localhost" in live.tasks()["one.bin"]["source_url"]

    menu("two.bin")
    click("ctx-details")
    live.send("frame 30")
    live.shot("2_details")
    click("sheet-usehost0")
    wait("the details' switch brings it too", live.state("two.bin", "completed"), 45, settle=True)
    click("sheet-close")
    assert next(live.folder.rglob("two.bin")).read_bytes() == BODY

    # Two stopped downloads of one name and size from two hosts.
    live.add("slow/a/pack.bin")
    wait("the first runs", lambda: (t := live.tasks().get("pack.bin")) and t["state"] == "downloading" and t["size"], 30, settle=True)
    first = live.tasks()["pack.bin"]["id"]
    menu("pack.bin")
    click("ctx-pause")
    wait("paused", live.state("pack.bin", "paused"), settle=True)
    live.send("key ctrl-n")
    live.send("frame 2")
    live.send(f'type "{other}/slow/b/pack.bin"')
    live.checked()
    click("add-url-submit")
    packs = lambda: live.rows("SELECT id, state, size, source_url FROM tasks WHERE source_url LIKE '%pack.bin'")
    second = wait("the second runs", lambda: [t for t in packs() if t["id"] != first and t["state"] == "downloading" and t["size"]], 30, settle=True)[0]["id"]
    live.shot("3_same")
    live.send(f'click id:"row-{second}" right')
    live.send("frame 2")
    click("ctx-pause")
    wait("both paused", lambda: {t["state"] for t in packs()} == {"paused"}, settle=True)
    live.send(f'click id:"row-{second}" right')
    live.send("frame 2")
    live.shot("4_backup_menu")
    assert "127.0.0.1" in live.label("ctx-backuphost"), live.label("ctx-backuphost")
    click("ctx-backuphost")
    wait("one download is left, with the other's address as backup", lambda: [t["id"] for t in packs()] == [first], settle=True)
    kept = live.rows("SELECT alternates_json FROM tasks WHERE id=?", first)[0]["alternates_json"]
    assert "//localhost" in kept, kept
    live.shot("5_joined")

"""Several at once: Retry failed in the selection bar, a package's tick, "Show" on a link that is there already,
and in History packages, selection, keys and deleting many."""

from .server import Files
from .session import Live

PARTS = ("set.part1.zip", "set.part2.zip")


class Handler(Files):
    mended = False

    def reply(self, body: bool) -> None:
        if "/later/" in self.path and not Handler.mended:
            return self.send_error(404)
        super().reply(body)


def check(live: Live) -> None:
    wait, click, shown, send = live.wait, live.click, live.shown, live.send
    tasks = live.tasks

    def row(name: str) -> str:
        return f'row-{tasks()[name]["id"]}'

    live.ready()
    for name in ("later/a.bin", "later/b.bin"):
        live.add(name)
    wait("both fail", lambda: all(t["state"] == "failed" for t in tasks().values()) and len(tasks()) == 2, 45, settle=True)
    live.copy(" ".join(f"{live.base}/{name}" for name in PARTS))
    send("key ctrl-n")
    send("frame 2")
    live.checked()
    click("add-url-submit")
    wait("the parts complete", lambda: all(tasks().get(n, {}).get("state") == "completed" for n in PARTS), 45, settle=True)
    live.keep_archive()
    live.copy("")

    package = f'package-{tasks()[PARTS[0]]["package_key"]}'
    click(f"select-{package}")
    send("frame 2")
    assert live.find(f'id:"{package}"')[0]["selected"], "the package is not selected"
    click("selection-remove")
    wait("the package's tick takes all its parts", lambda: shown('id:"del-confirm"'))
    live.shot("1_package_remove")
    print("    ", [e["label"] for e in live.find("role:button") if e["path"][-1].startswith("del-")])
    send("key escape")
    send("frame 2")
    live.shot("1_package_ticked")
    click("selection-clear")

    Handler.mended = True
    for name in ("a.bin", "b.bin"):
        click(f"select-{row(name)}")
    live.shot("2_retry_failed")
    assert "2" in live.label("selection-retry"), live.label("selection-retry")
    click("selection-retry")
    wait("Retry failed brings both", lambda: all(tasks()[n]["state"] == "completed" for n in ("a.bin", "b.bin")), 45, settle=True)
    click("selection-clear")

    # A link that waits already: "Show" brings its row into view, from another page too.
    live.add("slow/wait.bin")
    wait("it downloads", live.state("wait.bin", "downloading"), 30, settle=True)
    send(f'click id:"{row("wait.bin")}" right')
    send("frame 2")
    click("ctx-pause")
    wait("paused", live.state("wait.bin", "paused"), settle=True)
    live.add("slow/wait.bin")
    wait("it says it is there", lambda: shown('id:"toast-action-0"'))
    assert live.label("toast-action-0") == "View", live.label("toast-action-0")
    live.go("settings")
    click("toast-action-0")
    wait("Show goes to its row", lambda: shown(f'id:"{row("wait.bin")}"') and live.find(f'id:"{row("wait.bin")}"')[0]["selected"], settle=True)
    live.shot("3_shown")

    # History.
    def listed() -> list[dict]:
        return [r for r in live.find("role:treeitem") if r["path"][-1].startswith("hist-row-")]

    def at(words: str) -> str:
        return next(r["path"][-1] for r in listed() if (r["label"] or "").startswith(words))

    def picked() -> int:
        return sum(1 for r in listed() if r["selected"])

    live.go("history")
    wait("History lists them", lambda: len(listed()) == 3, 20, settle=True)
    click(at("set"))
    assert picked() == 1, "the package is one selected row"
    assert shown('id:"history-delete"'), "no selection bar"
    live.shot("4_history_package")
    send("wait 900")
    send(f'click id:"{at("set")}" count=2')
    send("frame 3")
    assert len(listed()) == 5 and picked() == 3, (len(listed()), picked(), "its parts are selected with it")
    send("wait 900")  # Two double clicks in one instant count as one in a checked window.
    send(f'click id:"{at("set")}" count=2')
    send("frame 3")
    assert len(listed()) == 3, ("the package does not close", len(listed()))
    send("key escape")
    send("frame 2")
    assert picked() == 0 and not shown('id:"history-delete"'), "Escape keeps the selection"
    click(at("a.bin"))
    click(at("b.bin"), "mods=ctrl")
    assert picked() == 2, ("Ctrl+click", picked())
    click("history-unselect")
    assert picked() == 0
    click(at("a.bin"))
    click(next(r["path"][-1] for r in reversed(listed()) if r["path"][-1] != at("a.bin")), "mods=shift")
    assert picked() >= 2, ("Shift+click", picked())
    send("key ctrl-a")
    send("frame 2")
    assert picked() == 3, ("Ctrl+A", picked())
    live.shot("5_history_all")
    send("key escape")
    click(at("a.bin"))
    click(at("b.bin"), "mods=ctrl")
    click("history-delete")
    wait("Delete in the bar takes both, from Downloads too", lambda: len(listed()) == 1 and not {"a.bin", "b.bin"} & set(tasks()), settle=True)
    click(at("set"))
    send("key delete")
    wait("the Delete key takes the whole package", lambda: not listed() and not set(PARTS) & set(tasks()), settle=True)
    assert set(tasks()) == {"wait.bin"}, tasks().keys()
    assert all(next(live.folder.rglob(name)).is_file() for name in ("a.bin", "b.bin")), "the files must stay"

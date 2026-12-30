"""The Downloads page: add, pause, move, rename, resume, details and remove."""

from .server import BODY
from .session import Live


def check(live: Live) -> None:
    ui, folder = live.ui, live.folder
    tasks, state, add, shown = live.tasks, live.state, live.add, live.shown

    def wait(what: str, ready, seconds: float = 20.0):
        return live.wait(what, ready, seconds, settle=True)

    wait("engine ready", lambda: (folder / "downloads.sqlite3").exists() and tasks() == {})
    ui.send("wait 1500")
    live.shot("0_start")
    ui.send('click id:"wiz-close"')
    ui.send('click id:"tour-skip"')

    add("slow.bin")
    slow = wait("a pasted link downloads", lambda: (t := state("slow.bin", "downloading")()) and t["completed_bytes"] > 0 and t)
    row = f'id:"row-{slow["id"]}"'
    ui.send(f"move {row}")
    ui.send("frame 2")
    ui.send(f'click id:"pause-row-{slow["id"]}"')
    wait("the row's Pause button", state("slow.bin", "paused"))
    live.shot("1_paused")

    ui.send(f"click {row} right")
    ui.send("frame 2")
    ui.send('click id:"ctx-top"')
    wait("Move to top", lambda: tasks()["slow.bin"]["priority"] == 100)

    ui.send(f"click {row}")
    ui.send("key f2")
    ui.send("frame 2")
    ui.send("key ctrl-a")
    ui.send('type "renamed.bin"')
    ui.send("key enter")
    wait("Rename with F2", lambda: tasks()["slow.bin"]["display_name"] == "renamed.bin")

    add("gone.bin")
    gone = wait("a dead link fails", state("gone.bin", "failed"), 45.0)
    add("fast.bin")
    fast = wait("a second download completes", state("fast.bin", "completed"))
    assert not fast["destination"].startswith("\\\\?"), f"raw Windows path: {fast['destination']}"
    live.shot("2_mixed")

    ui.send(f"click {row} right")
    ui.send("frame 2")
    ui.send('click id:"ctx-resume"')
    wait("Resume from the menu", state("slow.bin", "completed"), 40.0)
    saved = {path.name: path.read_bytes() for path in (folder / "downloads").rglob("*.bin")}
    assert BODY in saved.values(), f"wrong bytes on disk: { {name: len(data) for name, data in saved.items()} }"
    print(f"ok  files on disk are byte for byte right: {sorted(saved)}")

    ui.send(f'click id:"row-{fast["id"]}"')
    ui.send("key f2")
    ui.send("key escape")
    ui.send(f'click id:"row-{gone["id"]}"')
    ui.send(f'click id:"row-{gone["id"]}"')
    ui.send("frame 30")
    assert shown('id:"details-sheet"'), "the details sheet did not open"
    live.shot("3_details")
    ui.send('click id:"sheet-close"')

    ui.send(f'click id:"select-row-{gone["id"]}"')
    ui.send("frame 2")
    ui.send('click id:"selection-remove"')
    ui.send("frame 2")
    ui.send('click id:"del-confirm"')
    wait("Remove from the selection bar", lambda: "gone.bin" not in tasks())
    assert set(tasks()) == {"slow.bin", "fast.bin"}, "only the ticked download may go"

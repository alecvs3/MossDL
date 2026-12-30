"""Keys for files on the Downloads page: rename (also on disk), copy, show, details, menu, pause and resume. And the speed chart."""

import os

from .session import Live


def check(live: Live) -> None:
    wait = live.wait
    state = lambda name: live.tasks()[name]["state"]
    row = lambda name: f'id:"row-{live.tasks()[name]["id"]}"'
    copied = lambda: live.clipboard.read_text(encoding="utf-8")
    on_disk = lambda: {path.name for path in (live.folder / "downloads").rglob("*") if path.is_file()}

    opened = live.folder / "opened.txt"
    os.environ["MOSSDL_DRIVER_OPENED"] = str(opened)
    live.restart()
    live.ready()
    send = live.send

    live.add("fast.bin")
    wait("a file is finished", lambda: state("fast.bin") == "completed")
    task = live.tasks()["fast.bin"]["id"]
    send(f'click id:"row-{task}"')
    send("key f2")
    send("frame 3")
    live.shot("1_rename")
    # Only the name is marked, so what is typed keeps the extension.
    send('type "holiday"')
    send("key enter")
    wait("F2 renames the download", lambda: any(t["id"] == task and t["display_name"] == "holiday.bin" for t in live.tasks().values()))
    wait("and the file on disk", lambda: "holiday.bin" in on_disk() and "fast.bin" not in on_disk())

    send("key ctrl-shift-c")
    wait("Ctrl+Shift+C copies its path", lambda: copied().endswith("holiday.bin"))
    send("key ctrl-c")
    wait("Ctrl+C copies its address", lambda: copied() == f"{live.base}/fast.bin")
    send("key ctrl-enter")
    wait("Ctrl+Enter shows it in its folder", lambda: opened.is_file() and "holiday.bin" in opened.read_text(encoding="utf-8"))
    send("key shift-f10")
    send("frame 3")
    assert live.shown('id:"context-menu"'), "Shift+F10 opened no menu"
    live.shot("2_menu")
    send("key escape")

    live.add("slow.bin")
    wait("bytes arrive", lambda: state("slow.bin") == "downloading" and live.tasks()["slow.bin"]["completed_bytes"] > 0)
    send(f"click {row('slow.bin')}")
    send("key f2")
    send('type "running"')
    send("wait 1200")
    send("key enter")
    wait("F2 renames a running download", lambda: live.tasks()["slow.bin"]["display_name"] == "running.bin")
    assert state("slow.bin") in {"downloading", "completed"}, "renaming stopped it"
    send("key alt-enter")
    wait("Alt+Enter opens the details, with the chart", lambda: live.shown('id:"sheet-chart"'), settle=True)
    send("wait 1500")
    live.shot("3_chart")
    send("key ctrl-p")
    wait("Ctrl+P pauses", lambda: state("slow.bin") == "paused")
    send('move id:"sheet-chart"')
    send("frame 3")
    live.shot("4_chart_pointer")
    send("key ctrl-r")
    wait("Ctrl+R goes on", lambda: state("slow.bin") in {"downloading", "queued", "completed"})
    wait("it is saved under the new name", lambda: "running.bin" in on_disk() and state("slow.bin") == "completed", 60)
    send("key escape")
    send("key delete")
    send("frame 3")
    assert live.shown('id:"del-confirm"'), "after Escape the row must keep the focus"

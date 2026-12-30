"""The bar at the bottom: choose which download it shows, pause it, go on, open its details and stop it."""

import os

from .session import Live


def check(live: Live) -> None:
    wait, click = live.wait, live.click
    state = lambda name: live.tasks()[name]["state"]
    shown = lambda: live.label("dock-title")

    opened = live.folder / "opened.txt"
    os.environ["MOSSDL_DRIVER_OPENED"] = str(opened)
    live.restart()
    live.ready()
    assert not live.shown('id:"dock-title"'), "nothing runs yet"
    live.add("slow1.bin")
    live.add("slow2.bin")
    wait("both download", lambda: state("slow1.bin") == state("slow2.bin") == "downloading")
    wait("the bar shows one of them", lambda: shown() in {"slow1.bin", "slow2.bin"})
    other = "slow1.bin" if shown() == "slow2.bin" else "slow2.bin"
    click("dock-title")
    live.shot("1_list")
    click(f"dock-pick-{live.tasks()[other]['id']}")
    wait("the other one can be chosen", lambda: shown() == other)
    # The chart needs a few speeds; a download paused at once has none.
    wait("bytes arrive", lambda: live.tasks()[other]["completed_bytes"] > 1024**2, settle=True)
    click("dock-pause")
    wait("Pause", lambda: state(other) == "paused")
    wait("it stays in the bar", lambda: live.shown('id:"dock-resume"') and shown() == other)
    click("dock-details")
    wait("its details open", lambda: live.shown('id:"sheet-close"'))
    live.shot("2_details")
    now = live.label("sheet-chart")
    live.send('move id:"sheet-chart"')
    live.send("frame 2")
    wait("the chart tells the speed under the pointer", lambda: live.label("sheet-chart") != now)
    live.shot("3_chart")
    click("sheet-copy")
    wait("the address is copied", lambda: live.clipboard.read_text(encoding="utf-8") == f"{live.base}/{other}")
    click("sheet-path")
    wait("the path opens its folder", lambda: opened.is_file() and opened.read_text(encoding="utf-8").strip())
    click("sheet-close")
    click("dock-resume")
    wait("Resume", lambda: state(other) in {"downloading", "queued"})
    wait("Pause is back", lambda: live.shown('id:"dock-pause"') and shown() == other)
    click("dock-stop")
    wait("Stop keeps what has arrived", lambda: state(other) == "paused")
    assert live.shown('id:"dock-resume"'), "a stopped download cannot go on"
    first = {"slow1.bin": "slow2.bin", "slow2.bin": "slow1.bin"}[other]
    assert state(first) in {"downloading", "completed"}, "it acted on the wrong one"

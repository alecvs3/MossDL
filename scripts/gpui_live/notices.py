"""Windows notifications for downloads that finish or fail. A check never shows a real one: the text goes to a file."""

import json
import os

from .session import Live


def check(live: Live) -> None:
    wait = live.wait
    file = live.folder / "notices.txt"
    os.environ["MOSSDL_DRIVER_NOTICES"] = str(file)
    live.restart()
    live.ready()
    told = lambda: [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines()] if file.exists() else []
    about = lambda name: [notice for notice in told() if name in notice["body"]]

    live.add("alone.bin")
    wait("a finished download is told", lambda: about("alone.bin"), 40)
    notice = about("alone.bin")[0]
    assert notice["title"] == "Download complete" and notice["actions"] == ["open", "folder"], notice
    assert notice["tag"] == live.tasks()["alone.bin"]["id"], notice

    live.add("slow/later.bin")
    wait("a slow one runs", live.state("later.bin", "downloading"), 30)
    assert not about("later.bin"), "told before it ended"
    live.go("settings")
    live.click("stab-notifications")
    live.click("sw-notifComplete")
    wait("its switch is off", lambda: live.setting("ui_settings")["notifications"]["notifComplete"] is False)
    wait("it finishes", live.state("later.bin", "completed"), 60, settle=True)
    assert not about("later.bin"), "told although the switch is off"
    print("ok  the switch keeps it quiet", flush=True)
    live.click("sw-notifComplete")
    wait("the switch is on", lambda: live.setting("ui_settings")["notifications"]["notifComplete"] is True)
    live.go("downloads")

    live.restart()
    live.ready()
    live.send("wait 2500")
    assert len(told()) == 1, f"old downloads are told again: {told()}"
    print("ok  a restart tells nothing again", flush=True)

    live.add("gone.bin")
    wait("a dead link fails", live.state("gone.bin", "failed"), 45)
    wait("a failed download is told, with the reason", lambda: about("gone.bin"))
    notice = about("gone.bin")[0]
    assert notice["title"] == "Download failed" and "\n" in notice["body"] and live.base not in notice["body"], notice

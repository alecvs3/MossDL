"""Explore's list: filters, groups, keys, checking and copying links, another folder, pasted links; and turning a plugin off."""

import os

from .explore import LISTING
from .server import BODY, Files
from .session import Live


class Handler(Files):
    pages = {"/tools": LISTING, "/about": "<title>About</title>", "/contact": "<title>Contact</title>"}


def check(live: Live) -> None:
    other = live.folder / "another folder"
    other.mkdir()
    answer = live.folder / "picked.txt"
    answer.write_text(str(other), encoding="utf-8")
    os.environ["MOSSDL_DRIVER_FOLDER"] = str(answer)
    live.ui.close()
    live.open()
    wait, click, send = live.wait, live.click, live.send

    def rows() -> list[str]:
        return [row["label"] or "" for row in live.find("role:treeitem") if row["path"][-1].startswith("xr-")]

    def has(words: str) -> bool:
        return any(words in label for label in rows())

    def row_id(words: str) -> str:
        return next(row["path"][-1] for row in live.find("role:treeitem") if row["path"][-1].startswith("xr-") and words in (row["label"] or ""))

    def copied() -> str:
        return live.clipboard.read_text(encoding="utf-8") if live.clipboard.exists() else ""

    live.ready()
    live.go("explore")
    live.go("downloads")
    send("key ctrl-2")
    live.fill("explore-address", f"{live.base}/tools")
    send("key enter")
    wait("the page is listed", lambda: has("moss-tools-2.0.zip") and not live.shown('id:"explore-stop"'), 45)
    send("wait 1000")
    print("   ", rows())

    if not live.shown('id:"explore-kind-video"'):
        click("explore-toggle-filters")
    live.shot("1_filters")
    click("explore-kind-video")
    wait("only videos", lambda: has("intro-video.mp4") and not has("moss-tools-2.0.zip"))
    click("explore-filters-reset")
    wait("everything again", lambda: has("moss-tools-2.0.zip"))
    click("explore-size-large")
    wait("only large ones: none", lambda: not has("intro-video.mp4"))
    click("explore-size-any")
    click("explore-host-127.0.0.1")
    wait("one host", lambda: has("intro-video.mp4") and has("moss-tools-2.0.zip"))
    click("explore-filters-reset")
    click("explore-group")
    send("frame 2")
    live.shot("2_group")
    click("explore-group-file-type")
    send("wait 500")
    live.shot("3_grouped")
    print("   ", rows())

    # Keys, copying and checking.
    click(row_id("moss-tools-2.0.zip"))
    send("key ctrl-c")
    wait("Ctrl+C copies the link", lambda: copied().endswith("/files/moss-tools-2.0.zip"))
    send("key ctrl-a")
    click("explore-copy")
    wait("Ctrl+A and Copy take them all", lambda: "intro-video.mp4" in copied() and "moss-tools-2.0.pdf" in copied())
    send("key escape")
    click(f"explore-check-{next(at for at, label in enumerate(rows()) if '.pdf' in label)}")
    live.shot("4_ticked")
    click("explore-download-to")
    wait("Download to another folder", live.state("moss-tools-2.0.pdf", "completed"), 45)
    assert (other / "moss-tools-2.0.pdf").read_bytes() == BODY, list(other.iterdir())
    click(row_id("intro-video.mp4"), "right")
    live.shot("5_menu")
    send("key escape")

    # Many links at once.
    live.copy(" ".join(f"{live.base}/files/{name}.zip" for name in ("one", "two", "gone-three")))
    send("key ctrl-l")
    send(f'type "{live.clipboard.read_text(encoding="utf-8")}"')
    send("key enter")
    wait("pasted links are listed", lambda: all(has(f"{name}.zip") for name in ("one", "two", "gone-three")), 45)
    click("explore-check-links")
    wait("checking finds the dead one", lambda: any("gone-three" in r and r.endswith("dead") for r in rows()) and any("one.zip" in r and r.endswith("live") for r in rows()), 30)
    print("   ", rows())
    live.shot("6_pasted")

    live.go("settings")
    click("stab-plugins")
    send("wait 1500")
    live.shot("7_plugins")
    switch = next(e for e in live.find("role:switch") if e["path"][-1].startswith("sw-plugin-"))["path"][-1]
    name = switch.removeprefix("sw-plugin-")
    click(switch)
    wait(f"the plugin {name} is off", lambda: live.label(switch) and not live.rows("SELECT enabled FROM plugin_health WHERE plugin_id=?", name)[0]["enabled"])

"""Explore: look a page up, narrow the list, add files, follow a button, paste links, and the list after a restart."""

import json

from .server import BODY, Files
from .session import Live

LISTING = """<!doctype html><title>Moss tools 2.0 - downloads</title><h1>Moss tools 2.0</h1>
<p>Everything for version 2.0. Pick the package for your system.</p>
<ul><li><a href="/files/moss-tools-2.0.zip">moss-tools-2.0.zip</a> 6 MB</li>
<li><a href="/files/moss-tools-2.0.pdf">Manual (PDF)</a></li>
<li><a href="/files/intro-video.mp4">intro-video.mp4</a></li>
<li><a href="/get/setup">Download the installer</a></li></ul>
<p><a href="/about">About us</a> <a href="/contact">Contact</a></p>"""
STEP = """<!doctype html><title>Your download</title><h1>Your download is ready</h1>
<p><a class="btn" href="/files/moss-setup.exe" download>Download moss-setup.exe</a></p>"""


class Handler(Files):
    pages = {
        "/tools": LISTING,
        "/get/setup": STEP,
        "/about": "<!doctype html><title>About</title><p>About.</p>",
        "/contact": "<!doctype html><title>Contact</title><p>Contact.</p>",
        "/slow-page": LISTING,
    }


def check(live: Live) -> None:
    wait = live.wait

    def rows() -> list[str]:
        return [row["label"] or "" for row in live.find("role:treeitem") if row["path"][-1].startswith("xr-")]

    def row(words: str) -> int:
        found = [at for at, label in enumerate(rows()) if words in label]
        assert found, f"{words} is not listed: {rows()}"
        return found[0]

    def row_id(words: str) -> str:
        return next(row["path"][-1] for row in live.find("role:treeitem") if row["path"][-1].startswith("xr-") and words in (row["label"] or ""))

    def has(words: str) -> bool:
        return any(words in label for label in rows())

    def look_at(page: str) -> None:
        live.fill("explore-address", f"{live.base}{page}")
        live.send("key enter")
        live.send("frame 2")

    def idle() -> bool:
        return not live.shown('id:"explore-stop"')

    live.ready()
    live.go("explore")
    live.shot("1_empty")
    look_at("/tools")
    wait("the page is looked up", lambda: has("moss-tools-2.0.zip") and idle(), 45)
    print("   ", rows())
    assert has("intro-video.mp4"), rows()
    live.send("wait 1500")
    live.shot("2_listed")

    # Search within the results.
    live.fill("explore-search", "video")
    wait("the search narrows the list", lambda: has("intro-video.mp4") and not has("moss-tools-2.0.zip"))
    live.send("key ctrl-a")
    live.send("key backspace")
    wait("an empty search shows everything", lambda: has("moss-tools-2.0.zip"))

    # Tick one and add it.
    live.click(f"explore-check-{row('moss-tools-2.0.zip')}")
    live.click("explore-download")
    wait("the ticked file is downloaded", live.state("moss-tools-2.0.zip", "completed"), 45)
    saved = next(live.folder.rglob("moss-tools-2.0.zip"))
    assert saved.read_bytes() == BODY, f"wrong bytes in {saved}"
    assert len(live.tasks()) == 1, live.tasks().keys()

    # A link to a step in between is followed to its file.
    live.click(row_id("installer"), "count=2")
    wait("the file behind a link appears", lambda: has("moss-setup.exe") and idle(), 60)
    live.send("wait 500")
    live.shot("3_followed")
    live.click(f"explore-check-{row('moss-setup.exe')}")
    live.click("explore-download")
    wait("and is downloaded", live.state("moss-setup.exe", "completed"), 45)

    # Remove from the results, and Undo.
    live.click(row_id("intro-video.mp4"))
    live.send("key delete")
    wait("a row is removed", lambda: not has("intro-video.mp4"))
    live.click("explore-undo")
    wait("Undo brings it back", lambda: has("intro-video.mp4"))
    assert len(live.tasks()) == 2, "removing a row must not touch Downloads"

    # The list is still there after a restart.
    live.restart()
    live.ready()
    live.go("explore")
    wait("the last results come back", lambda: has("moss-tools-2.0.zip"))

    # Stop, a page that is gone, and one that answers again.
    look_at("/slow-page")
    wait("a look-up can be stopped", lambda: live.shown('id:"explore-stop"'), 5)
    live.click("explore-stop")
    wait("it stops at once", idle, 3)
    look_at("/gone-page")
    wait("a missing page is told", lambda: idle() and has("HTTP 404"), 45)
    live.send("frame 5")
    live.shot("4_gone")
    live.send("resize 900 600")
    look_at("/tools")
    wait("the next page is listed", lambda: has("moss-tools-2.0.zip") and idle(), 45)
    live.shot("5_small")

"""An archive's password: remembered for the site, suggested on its next archive, and skipped."""

from .dialogs import SECRET, locked_zip, unpack_by_itself
from .server import Files
from .session import Live

PASSWORD = "moss-42"


class Handler(Files):
    files = {
        "/first.zip": locked_zip("first.txt", SECRET, PASSWORD),
        "/second.zip": locked_zip("second.txt", SECRET, PASSWORD),
        "/third.zip": locked_zip("third.txt", SECRET, "another-7"),
        "/fourth.zip": locked_zip("fourth.txt", SECRET, "another-8"),
    }
    # Passwords are kept for the site of the page a link was found on, so the links come from Explore.
    pages = {"/shelf": "<title>Shelf</title>" + "".join(f'<p><a href="/{n}.zip">{n}.zip</a></p>' for n in ("first", "second", "third", "fourth"))}


def check(live: Live) -> None:
    unpack_by_itself(live)
    live.ready()
    wait, click, shown = live.wait, live.click, live.shown

    def unpacked(name: str) -> bool:
        return any(path.read_bytes() == SECRET for path in live.folder.rglob(name))

    live.go("explore")
    live.fill("explore-address", f"{live.base}/shelf")
    live.send("key enter")

    def rows() -> list[dict]:
        return [r for r in live.find("role:treeitem") if r["path"][-1].startswith("xr-")]

    wait("the page is listed", lambda: any("first.zip" in (r["label"] or "") for r in rows()) and not shown('id:"explore-stop"'), 45, settle=True)

    def add(name: str) -> None:
        live.go("explore")
        at = next(i for i, r in enumerate(rows()) if name in (r["label"] or ""))
        click(f"explore-check-{at}")
        click("explore-download")
        wait(f"{name} is added", lambda: name in live.tasks())
        click(f"explore-check-{at}")
        live.go("downloads")

    def asks(name: str):
        return wait(f"{name} asks", lambda: (t := live.tasks().get(name)) and t["stage"] == "archive_needs_user" and t, 45, settle=True)

    def open_for(name: str) -> None:
        live.send(f'click id:"row-{live.tasks()[name]["id"]}" right')
        live.send("frame 2")
        click("ctx-password")
        wait("the question is open", lambda: shown('id:"password-remember"'), settle=True)

    add("first.zip")
    asks("first.zip")
    open_for("first.zip")
    live.send(f'type "{PASSWORD}"')
    click("password-remember")
    live.shot("1_remember")
    click("password-submit")
    wait("it unpacks", lambda: unpacked("first.txt"), 40, settle=True)

    add("second.zip")
    asks("second.zip")
    open_for("second.zip")
    wait("the site's password is suggested", lambda: shown('id:"password-hint-0"'), settle=True)
    live.shot("2_suggested")
    assert PASSWORD in live.label("password-hint-0"), live.label("password-hint-0")
    click("password-hint-0")
    click("password-submit")
    wait("the suggestion unpacks it", lambda: unpacked("second.txt"), 40, settle=True)

    add("third.zip")
    asks("third.zip")
    open_for("third.zip")
    assert not shown('id:"password-skip"'), "nothing to skip to"
    live.send("key escape")
    wait("Esc closes the question", lambda: not shown('id:"password-submit"'))
    assert live.tasks()["third.zip"]["stage"] == "archive_needs_user"

    add("fourth.zip")
    asks("fourth.zip")
    for name in ("third.zip", "fourth.zip"):
        click(f'select-row-{live.tasks()[name]["id"]}')
    open_for("third.zip")
    click("password-skip")
    wait("Skip goes to the next archive", lambda: shown('id:"password-submit"') and shown('id:"password-remember"'), settle=True)
    live.shot("3_next")
    live.send('type "another-8"')
    click("password-submit")
    wait("the second of the two unpacks", lambda: unpacked("fourth.txt"), 40, settle=True)
    assert not unpacked("third.txt"), "the skipped one was unpacked"

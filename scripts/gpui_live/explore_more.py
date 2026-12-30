"""Explore: a page behind a user and password, kept for the site, and the right-click menus."""

import base64

from .explore import LISTING
from .server import Files
from .session import Live

MEMBERS = LISTING


class Handler(Files):
    signed_in: set[str] = set()

    def reply(self, body: bool) -> None:
        if self.path.startswith("/vault"):
            if self.headers["Authorization"] != "Basic " + base64.b64encode(b"moss:s3cret").decode():
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="vault"')
                self.send_header("Content-Length", "0")
                return self.end_headers()
            self.signed_in.add(self.path)
            return self.send(MEMBERS.encode(), "text/html", body)
        super().reply(body)


def check(live: Live) -> None:
    wait, click, shown = live.wait, live.click, live.shown
    send = lambda command: live.send(command)

    def rows() -> list[dict]:
        return [r for r in live.find("role:treeitem") if r["path"][-1].startswith("xr-")]

    def names() -> str:
        return " | ".join(r["label"] or "" for r in rows())

    def idle() -> bool:
        return not shown('id:"explore-stop"')

    def look() -> None:
        live.fill("explore-address", f"{live.base}/vault")
        send("key enter")
        send("frame 2")

    def listed() -> bool:
        return "intro-video.mp4" in names() and idle()

    live.ready()
    live.go("explore")
    look()
    wait("without a password there is nothing", lambda: idle() and rows(), 45, settle=True)
    assert "moss-tools-2.0.zip" not in names(), names()
    click("explore-auth")
    live.fill("explore-auth-user", "moss")
    live.fill("explore-auth-password", "s3cret")
    click("explore-auth-save")
    live.shot("1_sign_in")
    click("explore-auth-done")
    look()
    wait("with them the files are listed", listed, 45, settle=True)
    # Kept for the site: cleared from the boxes, another of its pages still opens. (A checked engine keeps secrets
    # in memory only, so a restart cannot be tried here.)
    click("explore-auth")
    click("explore-auth-clear")
    click("explore-auth-done")
    live.fill("explore-address", f"{live.base}/vault/second")
    send("key enter")
    wait("the kept password is used again", lambda: "/vault/second" in Handler.signed_in and idle(), 45, settle=True)

    def entries() -> dict[str, str]:
        found = live.find("role:menuitem")
        return {e["label"] or "": e["path"][-1] for e in found if e["path"][-1].startswith("explore-menu-")}

    def pick(words: str) -> None:
        menu = entries()
        assert any(words in label for label in menu), f"no '{words}' in {list(menu)}"
        click(next(id for label, id in menu.items() if words in label))

    if "intro-video.mp4" not in names():
        click("explore-auth")
        live.fill("explore-auth-user", "moss")
        live.fill("explore-auth-password", "s3cret")
        click("explore-auth-done")
        look()
        wait("listed again", listed, 45, settle=True)

    def right(words: str) -> None:
        row = next(r for r in rows() if words in (r["label"] or ""))
        click(row["path"][-1], "right")

    right("intro-video.mp4")
    live.shot("3_file_menu")
    print("    file menu:", list(entries()))
    pick("Copy address")
    wait("the address is copied", lambda: live.clipboard.read_text(encoding="utf-8").endswith("/files/intro-video.mp4"))
    right("intro-video.mp4")
    pick("Copy file name")
    wait("the name is copied", lambda: live.clipboard.read_text(encoding="utf-8") == "intro-video.mp4")
    for name in ("intro-video.mp4", "moss-tools-2.0.zip"):
        click(f'explore-check-{next(at for at, r in enumerate(rows()) if name in (r["label"] or ""))}')
    right("intro-video.mp4")
    live.shot("4_selection_menu")
    print("    selection menu:", list(entries()))
    pick("to Downloads")
    wait("the menu downloads both ticked", lambda: {"intro-video.mp4", "moss-tools-2.0.zip"} <= set(live.tasks()), 45)
    right("installer")
    pick("Remove from")
    wait("the menu removes a row", lambda: "installer" not in names())
    print("    rows:", [(r["path"][-1], r["label"]) for r in rows()])

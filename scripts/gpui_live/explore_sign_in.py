"""Explore: a page that needs the user's own cookies, and the addresses looked at before."""

from .explore import LISTING
from .server import Files
from .session import Live


class Handler(Files):
    pages = {"/tools": LISTING, "/about": "<title>About</title>", "/contact": "<title>Contact</title>"}

    def reply(self, body: bool) -> None:
        if self.path == "/members":
            member = "member=yes" in (self.headers["Cookie"] or "")
            return self.send((LISTING.replace("moss-tools", "members-only") if member else "<title>Sign in</title><p>Members only.</p>").encode(), "text/html", body)
        super().reply(body)


def check(live: Live) -> None:
    wait, send, click = live.wait, live.send, live.click

    def rows() -> list[str]:
        return [r["label"] or "" for r in live.find("role:treeitem") if r["path"][-1].startswith("xr-")]

    def look_at(page: str) -> None:
        live.fill("explore-address", f"{live.base}{page}")
        send("key enter")
        send("frame 2")

    live.ready()
    live.go("explore")
    look_at("/members")
    wait("without signing in there is nothing", lambda: not live.shown('id:"explore-stop"') and rows(), 45, settle=True)
    assert not any("members-only" in r for r in rows()), rows()
    click("explore-auth")
    # The box for cookies takes several lines and has a name for screen readers but no id.
    box = next(e for e in live.find("role:multilinetextinput") if "ookie" in (e["label"] or ""))["bounds"]
    send(f'click {box["x"] + 20:.0f} {box["y"] + 12:.0f}')
    send('type "member=yes"')
    send("frame 2")
    live.shot("4_sign_in")
    click("explore-auth-done")
    look_at("/members")
    wait("with the cookie the files are listed", lambda: any("members-only" in r for r in rows()), 45)
    look_at("/tools")
    wait("another page", lambda: any("moss-tools" in r for r in rows()), 45, settle=True)
    live.restart()
    live.ready()
    live.go("explore")
    click("explore-recent")
    recent = [e["label"] or "" for e in live.find("role:menuitem")]
    assert any("/tools" in r for r in recent) and any("/members" in r for r in recent), recent
    live.shot("5_recent")
    print("ok  recent addresses are kept")

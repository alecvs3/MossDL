"""Explore: the words for the wanted file, which rank the results, and the menus of a source and of a group."""

from .explore import Handler
from .session import Live


def check(live: Live) -> None:
    wait, click, shown = live.wait, live.click, live.shown

    def rows() -> list[dict]:
        return [r for r in live.find("role:treeitem") if r["path"][-1].startswith("xr-")]

    def labels() -> list[str]:
        return [r["label"] or "" for r in rows()]

    def look() -> None:
        live.fill("explore-address", f"{live.base}/tools")
        live.send("key enter")
        live.send("frame 2")
        wait("the page is looked up", lambda: any(x.startswith("File") for x in labels()) and not shown('id:"explore-stop"'), 45, settle=True)

    def entries() -> dict[str, str]:
        return {e["label"] or "": e["path"][-1] for e in live.find("role:menuitem") if e["path"][-1].startswith("explore-menu-")}

    live.ready()
    live.go("explore")
    look()
    print("    without words:", labels())
    if not shown('id:"explore-describe"'):
        click("explore-filters")
    click("explore-describe")
    wait("the box for the words appears", lambda: shown('id:"explore-request"'))
    wait("the choice is kept", lambda: live.setting("ui_settings")["general"].get("exploreRequest") is True)
    live.fill("explore-request", "the manual as PDF")
    look()
    live.shot("1_ranked")
    print("    with words:", labels())
    starred = [x for x in labels() if x.startswith("File") and "pdf" in x.lower()]
    assert starred, labels()

    source = next(r["path"][-1] for r in rows() if r["path"][-1].startswith("xr-crawl"))
    click(source, "right")
    live.shot("2_source_menu")
    menu = entries()
    print("    source menu:", list(menu))
    click(next(i for label, i in menu.items() if label == "Copy page address"))
    wait("the page's address is copied", lambda: live.clipboard.read_text(encoding="utf-8") == f"{live.base}/tools")

    group = next(r["path"][-1] for r in rows() if r["label"].startswith("Group"))
    click(group, "right")
    menu = entries()
    print("    group menu:", list(menu))
    click(next(i for label, i in menu.items() if label.startswith("Select")))
    wait("the group's Select ticks its files", lambda: any(r["selected"] for r in rows()) and shown('id:"explore-download"'), settle=True)
    click("explore-download")
    wait("and they download", lambda: len(live.tasks()) >= 1, 45)
    print("    added:", sorted(live.tasks()))

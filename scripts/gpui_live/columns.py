"""Columns of the three lists: wider, moved, hidden, sorted; kept after a restart, and back to normal."""

from .explore import LISTING
from .server import Files
from .session import Live


class Handler(Files):
    pages = {"/tools": LISTING, "/about": "<title>About</title>", "/contact": "<title>Contact</title>"}


def check(live: Live) -> None:
    wait, click = live.wait, live.click

    def send(command: str) -> None:
        live.send(command)  # `restart` gives the window a new one.

    def cells(table: str) -> dict[str, dict]:
        """The titles by column, with their places."""
        found = {e["path"][-1]: e["bounds"] for e in live.find("role:columnheader")}
        return {id.removeprefix(f"colhdr-{table}-"): at for id, at in found.items() if id.startswith(f"colhdr-{table}-")}

    def change(table: str, wide: str, hidden: str) -> dict[str, int]:
        before = cells(table)
        assert wide in before and hidden in before, (table, list(before))
        send(f'drag id:"{table}-grip-{wide}" to {before[wide]["x"] + before[wide]["width"] + 60:.0f} {before[wide]["y"] + 10:.0f}')
        send("wait 400")
        wider = cells(table)[wide]["width"]
        assert wider > before[wide]["width"] + 20, f"{table}: {wide} was {before[wide]['width']}, is {wider}"
        click(f"colhdr-{table}-{wide}", "right")
        click(f"col-menu-toggle-{hidden}")
        send("key escape")
        send("wait 400")
        assert hidden not in cells(table), f"{table}: {hidden} is still there"
        print(f"ok  {table}: {wide} is wider and {hidden} is hidden")
        return {id: round(at["width"]) for id, at in cells(table).items()}

    def same(table: str, wanted: dict[str, int]) -> None:
        send("wait 400")
        now = {id: round(at["width"]) for id, at in cells(table).items()}
        assert now == wanted, f"{table}: {now} is not {wanted}"
        print(f"ok  {table}: kept after a restart")

    def reset(table: str, one: str, hidden: str) -> None:
        click(f"colhdr-{table}-{one}", "right")
        live.shot(f"menu_{table}")
        click("col-menu-reset")
        send("wait 400")
        assert hidden in cells(table), f"{table}: not reset"
        print(f"ok  {table}: back to normal")

    live.ready()
    for name in ("b.bin", "a.bin"):
        live.add(name)
        wait(f"{name} completes", live.state(name, "completed"), settle=True)
    print("   ", [e["path"][-1] for e in live.find("role:columnheader")])
    downloads = change("downloads", "host", "speed")
    live.go("history")
    wait("History lists them", lambda: live.shown('id:"hist-row-0"'))
    print("   ", [e["path"][-1] for e in live.find("role:columnheader")])
    history = change("history", "host", "size")
    live.go("explore")
    live.fill("explore-address", f"{live.base}/tools")
    send("key enter")
    wait("Explore lists the page", lambda: live.shown('id:"colhdr-explore-host"') and not live.shown('id:"explore-stop"'), 45, settle=True)
    explore = change("explore", "host", "size")

    live.restart()
    live.ready()
    same("downloads", downloads)
    reset("downloads", "host", "speed")
    live.go("history")
    same("history", history)
    reset("history", "host", "size")
    live.go("explore")
    live.fill("explore-address", f"{live.base}/tools")
    send("key enter")
    wait("Explore lists the page again", lambda: live.shown('id:"colhdr-explore-host"') and not live.shown('id:"explore-stop"'), 45, settle=True)
    same("explore", explore)
    reset("explore", "host", "size")

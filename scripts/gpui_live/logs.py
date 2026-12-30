"""The logs of the real engine and the shell: the count in the title bar, the drawer, its filters, and a window of their own."""

from .server import Files
from .session import Live


class Handler(Files):
    """The guard stops anything outside this computer, which the engine writes down as an error."""


def check(live: Live) -> None:
    wait, click = live.wait, live.click
    # Only what is in view is drawn, and the list stays at its end.
    lines = lambda: [e["path"][-1] for e in live.find("role:row") if e["path"][-1].startswith("log-line-")]
    text = lambda: live.clipboard.read_text(encoding="utf-8")

    live.ready()
    wait("the title bar counts", lambda: live.shown('id:"log-badge"'))
    live.send("key ctrl-`")
    wait("the drawer shows what the shell and the engine wrote", lines, settle=True)
    live.shot("1_drawer")
    live.add("alone.bin")
    wait("a download ends", live.state("alone.bin", "completed"), 40)
    live.fill("log-search", "alone")
    wait("new lines arrive while it is open", lambda: live.shown('id:"log-line-0"'), 20)
    live.copy("")
    click("log-copy")
    assert "alone" in text() and live.base not in text(), text()[:500]
    print("ok  the shown lines are copied, without links", flush=True)
    live.fill("log-search", "/no such [0-9]+ line/")
    wait("a search without a match says so", lambda: not live.shown('id:"log-line-0"'))
    live.send("key ctrl-a")
    live.send("key backspace")
    wait("they are back", lines)
    click("log-subsystem")
    wait("the parts can be chosen", lambda: live.shown('id:"log-sub-1"'))
    live.shot("2_parts")
    click("log-sub-1")
    click("log-cat-all")
    wait("the part has lines", lines)
    click(lines()[0])
    live.shot("3_unfolded")
    click("log-copy-event")
    assert '"subsystem"' in text(), text()[:300]
    click("log-report")
    assert text().startswith("# MossDL Diagnostics Report") and "Total Log Events:" in text()
    print("ok  unfold, copy an event, copy the report", flush=True)

    before = live.find('id:"log-console"')[0]["bounds"]
    click("menu-view")
    live.shot("4_menu")
    live.send("key escape")
    live.restart()
    live.ready()
    assert not live.shown('id:"log-console"')
    click("menu-tools")
    click("mi-tools-toggle-logs")
    wait("the Tools menu opens it", lines)
    assert abs(live.find('id:"log-console"')[0]["bounds"]["height"] - before["height"]) < 2

    main = live.send("windows")["windows"][0]["id"]
    click("log-pop-out")
    wait("the logs get a window of their own", lambda: len(live.send("windows")["windows"]) == 2 and not live.shown('id:"log-console"'))
    own = next(w["id"] for w in live.send("windows")["windows"] if w["id"] != main)
    live.send(f"target {own}")
    wait("which reads by itself", lines)
    assert not live.shown('id:"log-pop-out"')
    live.shot("5_window")
    click("log-clear")
    wait("clear empties it", lambda: len(lines()) < 5)
    live.send(f"target {main}")
    assert live.shown('id:"nav-downloads"')

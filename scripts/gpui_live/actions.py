"""What can be done with downloads: menus, keys, row buttons, opening files, several at once, packages, History and accounts.

A checked window notes in a file what it would open, so nothing starts on this computer."""

import os

from .session import Live


def check(live: Live) -> None:
    log = live.folder / "opened.txt"
    os.environ["MOSSDL_DRIVER_OPENED"] = str(log)
    live.ui.close()
    live.open()
    wait, send, click = live.wait, live.send, live.click

    def opened(what: str, name: str, step: str) -> None:
        def noted() -> bool:
            lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
            return any(line.startswith(f"{what} ") and line.endswith(name) for line in lines)

        wait(step, noted)
        log.unlink()

    def row(name: str) -> str:
        return f'row-{live.tasks()[name]["id"]}'

    def states(*names: str) -> set[str]:
        return {live.tasks()[name]["state"] for name in names}

    def menu(name: str, entry: str) -> None:
        click(f"menu-{name}")
        click(f"mi-{name}-{entry}")

    marks = {"downloads": 'id:"tb-pause"', "history": 'id:"history-search"', "settings": 'id:"stab-general"',
             "captchas": 'id:"captab-waiting"'}

    live.ready()
    live.add("slow1.bin")
    live.add("slow2.bin")
    wait("two download", lambda: states("slow1.bin", "slow2.bin") == {"downloading"}, settle=True)
    menu("file", "pause-all")
    wait("File > Pause all", lambda: states("slow1.bin", "slow2.bin") == {"paused"}, settle=True)
    menu("file", "resume-all")
    wait("File > Resume all", lambda: states("slow1.bin", "slow2.bin") <= {"downloading", "queued", "completed"}, settle=True)
    send("key ctrl-shift-p")
    wait("Ctrl+Shift+P", lambda: states("slow1.bin", "slow2.bin") == {"paused"}, settle=True)
    send("key ctrl-shift-r")
    wait("Ctrl+Shift+R", lambda: states("slow1.bin", "slow2.bin") <= {"downloading", "queued", "completed"}, settle=True)

    # Several rows: ticks, the menu on one of them, and the bar below.
    for name in ("slow1.bin", "slow2.bin"):
        click(f"select-{row(name)}")
    click(row("slow1.bin"), "right")
    click("ctx-pause")
    wait("the row menu acts on the whole selection", lambda: states("slow1.bin", "slow2.bin") == {"paused"}, settle=True)
    live.shot("1_selection")
    click("selection-resume")
    wait("Resume in the selection bar", lambda: states("slow1.bin", "slow2.bin") <= {"downloading", "queued", "completed"}, settle=True)
    click("selection-pause")
    wait("Pause in the selection bar", lambda: "paused" in states("slow1.bin", "slow2.bin"), settle=True)
    click("selection-clear")
    assert not live.shown('id:"selection-bar"'), "the selection stays"
    send("key ctrl-shift-r")
    wait("both complete", lambda: states("slow1.bin", "slow2.bin") == {"completed"}, 60, settle=True)

    # Opening a finished file, every way.
    send(f'click id:"{row("slow1.bin")}" count=2')
    opened("open", "slow1.bin", "a double click opens the file")
    if live.shown('id:"sheet-close"'):
        click("sheet-close")
    for entry, what in (("open", "open"), ("openwith", "open-with"), ("folder", "reveal")):
        click(row("slow2.bin"), "right")
        click(f"ctx-{entry}")
        opened(what, "slow2.bin", f"the menu's {entry}")
    send(f'move id:"{row("slow1.bin")}"')
    send("frame 2")
    for button, what in (("open", "open"), ("folder", "reveal")):
        click(f"{button}-{row('slow1.bin')}")
        opened(what, "slow1.bin", f"the row's {button} button")
    click(row("slow2.bin"), "right")
    click("ctx-details")
    send("frame 30")
    live.shot("2_details")
    for button, what in (("open", "open"), ("openwith", "open-with"), ("folder", "reveal")):
        if live.shown(f'id:"sheet-{button}"'):
            click(f"sheet-{button}")
            opened(what, "slow2.bin", f"the details' {button}")
        else:
            print(f"    the details have no {button} button")
    click("sheet-close")

    # A link that is there already.
    live.add("slow1.bin")
    wait("it says so", lambda: live.shown('id:"toast-action-0"'))
    live.shot("3_already")
    click("toast-action-0")
    opened("reveal", "slow1.bin", "Show in folder on the message")

    # A dead link says why and offers a retry.
    live.add("gone.bin")
    wait("a dead link fails", live.state("gone.bin", "failed"), 45, settle=True)
    tries = live.tasks()["gone.bin"]["revision"]
    send(f'move id:"{row("gone.bin")}"')
    send("frame 2")
    click(f"retry-{row('gone.bin')}")
    wait("the row's Retry", lambda: live.tasks()["gone.bin"]["revision"] > tries)
    wait("it fails again", live.state("gone.bin", "failed"), 45, settle=True)

    click(row("gone.bin"), "right")
    click("ctx-details")
    send("frame 30")
    live.shot("3_failed")
    assert not live.shown('id:"sheet-retry"'), "trying again cannot bring a deleted file back"
    click("sheet-close")

    live.copy(f"{live.base}/pasted.bin")
    send("key ctrl-shift-v")
    wait("Ctrl+Shift+V adds what was copied", lambda: "pasted.bin" in live.tasks())
    wait("and it downloads", live.state("pasted.bin", "completed"), 45, settle=True)
    live.copy("")
    menu("file", "add-url")
    assert live.shown('id:"add-url-submit"'), "File > Add download"
    send("key escape")
    send("frame 2")
    menu("file", "go-explore")
    assert live.shown('id:"explore-go"'), "File > Explore"
    print("ok  File > Add download and Explore")

    # Keys that change the page.
    for key, name in (("ctrl-3", "captchas"), ("ctrl-5", "history"), ("ctrl-,", "settings"), ("ctrl-1", "downloads")):
        send(f"key {key}")
        send("frame 2")
        assert live.shown(marks[name]), f"{key} does not open {name}"
    print("ok  the keys that change the page")
    menu("file", "go-history")
    wait("File > History", lambda: live.shown('id:"hist-row-0"'))
    labels = {r["path"][-1]: r["label"] for r in live.find("role:treeitem") if r["path"][-1].startswith("hist-row-")}
    at = next(id for id, label in labels.items() if label.startswith("slow2.bin"))
    send(f'click id:"{at}" count=2')
    opened("open", "slow2.bin", "a double click in History")
    click(at, "right")
    live.shot("4_history_menu")
    click("hist-menu-folder")
    opened("reveal", "slow2.bin", "Show in folder in History")

    # Accounts: kept without the secret, and gone again.
    live.go("settings")
    click("stab-accounts")
    click("account-add")
    click("account-provider")
    click("opt-generic")
    live.fill("account-label", "My host")
    live.fill("account-secret", "s3cret-value")
    live.shot("5_account")
    click("account-save")
    wait("an account is saved", lambda: any(a["label"] == "My host" for a in live.rows("SELECT * FROM provider_accounts")))
    assert "s3cret-value" not in str(live.rows("SELECT * FROM provider_accounts")), "the secret is in the database"
    wait("it is listed", lambda: live.shown('id:"account-remove-0"'))
    click("account-remove-0")
    click("account-remove-0")
    wait("and removed", lambda: live.rows("SELECT * FROM provider_accounts") == [])

    live.go("downloads")
    send("key ctrl-shift-l")
    send("frame 2")
    live.shot("6_clear")
    if live.shown('id:"clr-confirm"'):
        click("clr-confirm")
    wait("Ctrl+Shift+L clears the finished ones", lambda: set(live.tasks()) == {"gone.bin"})
    click("menu-file")
    live.ui.proc.stdin.write('click id:"mi-file-quit"\n')  # It ends before it can reply.
    live.ui.proc.stdin.flush()
    assert live.ui.proc.wait(timeout=20) == 0
    print("ok  File > Quit")

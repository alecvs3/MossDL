"""The title bar's View, Tools and Help menus, and what Settings keeps besides plain switches."""

import json

from .session import Live

MARKS = {"captchas": "captab-waiting", "routes": "proxy-toolbar", "history": "history-search", "settings": "stab-general", "explore": "explore-go", "downloads": "tb-pause"}


def check(live: Live) -> None:
    wait, send, click = live.wait, live.send, live.click

    def menu(name: str, entry: str) -> None:
        click(f"menu-{name}")
        click(f"mi-{name}-{entry}")
        send("frame 2")

    def saved(section: str, key: str) -> object:
        return live.setting("ui_settings", {}).get(section, {}).get(key)

    def height(id: str) -> float:
        return live.find(f'id:"{id}"')[0]["bounds"]["height"]

    live.ready()
    for page in ("captchas", "routes", "history", "settings", "explore", "downloads"):
        menu("view", f"go-{page}")
        if page != "routes":
            wait(f"View > {page}", lambda: live.shown(f'id:"{MARKS[page]}"'))
    usual = height("tb-pause")
    menu("view", "zoom-in")
    assert height("tb-pause") > usual, "zoom in"
    menu("view", "zoom-reset")
    assert height("tb-pause") == usual, "zoom reset"
    menu("view", "zoom-out")
    assert height("tb-pause") < usual, "zoom out"
    menu("view", "zoom-reset")
    print("ok  View > zoom")

    live.add("done.bin")
    wait("one completes", live.state("done.bin", "completed"), settle=True)
    click("menu-tools")
    live.shot("1_tools")
    entries = [e["path"][-1] for e in live.find("role:menuitem") + live.find("role:menuitemcheckbox")]
    print("   ", entries)
    click(next(e for e in entries if "clear" in e))
    send("frame 2")
    if live.shown('id:"clr-confirm"'):
        click("clr-confirm")
    wait("Tools > Clear completed", lambda: live.tasks() == {})
    for entry in ("shortcuts", "about"):
        menu("help", entry)
        assert live.find("role:dialog"), f"Help > {entry}"
        live.shot(f"2_{entry}")
        send("key escape")
        send("wait 500")
        assert not live.find("role:dialog"), f"{entry} stays open"
        print(f"ok  Help > {entry}")
    menu("help", "tutorial")
    live.shot("3_tutorial")
    send("key escape")

    # Settings that are more than a switch.
    live.go("settings")
    click("stab-notifications")
    live.shot("4_notifications")
    click("stab-plugins")
    wait("the plugins are listed", lambda: any(e["path"][-1].startswith("sw-plugin-") for e in live.find("role:switch")))
    everyone = len(live.find("role:switch"))
    click("plugin-search")
    send('type "mega"')
    wait("the search finds fewer", lambda: 0 < len(live.find("role:switch")) < everyone)
    live.shot("5_plugins")
    click("stab-captcha")
    send("frame 2")
    live.shot("6_captcha")
    secret = "0123456789abcdef0123456789abcdef"
    send('scroll id:"settings-scroll-body" 0 -4000')
    send("frame 2")
    click(next(e["path"][-1] for e in live.find("role:switch") if "2captcha" in (e["label"] or "")))
    send("wait 400")
    send('scroll id:"settings-scroll-body" 0 -4000')
    live.shot("6_captcha_end")
    box = next(e for e in live.find("role:textinput") + live.find("role:passwordinput") if "API key" in (e["label"] or ""))["bounds"]
    send(f'click {box["x"] + 30:.0f} {box["y"] + 10:.0f}')
    send(f"type {secret}")
    send("frame 2")
    click("captcha-key-save")
    send("wait 1500")
    live.shot("7_key")
    assert secret not in json.dumps(live.rows("SELECT * FROM settings")), "the key is in the database"
    print("ok  the solver's key is not in the database")

"""How the window looks: like Windows, larger in a wide window, a fixed size, a font, and the zoom after a restart."""

import json
import winreg

from PIL import Image
from verify_gpui_ui import OUT_DIR, mean_luma

from .session import Live

PERSONALIZE = r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"


def windows_is_light() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, PERSONALIZE) as key:
            return bool(winreg.QueryValueEx(key, "AppsUseLightTheme")[0])
    except FileNotFoundError:
        return True


def check(live: Live) -> None:
    def height() -> float:
        live.send("frame 2")
        return live.send('find id:"status-bar"')["elements"][0]["bounds"]["height"]

    def saved(key: str) -> object:
        return live.setting("ui_settings", {}).get("appearance", {}).get(key)

    def choose(key: str, value: str) -> None:
        live.send('scroll id:"settings-scroll-body" 0 6000')
        for _ in range(12):
            box = live.send(f'find id:"sel-{key}"')["elements"][0]["bounds"]
            if box["y"] < live.send('find id:"status-bar"')["elements"][0]["bounds"]["y"] - 260:
                break
            live.send('scroll id:"settings-scroll-body" 0 -150')
            live.send("frame 2")
        live.click(f"sel-{key}")
        live.click(f"opt-{value}")
        live.wait(f"{key} is {value}", lambda: saved(key) == value)

    def about(times: float, base: float) -> None:
        assert abs(height() / base - times) < 0.02, (height() / base, times)

    live.ready()
    live.add("slow.bin")
    live.wait("it finishes, with its progress on the taskbar button", lambda: live.tasks()["slow.bin"]["state"] == "completed", 40)
    log = (live.folder / "ui-stderr.log").read_text(encoding="utf-8")
    assert "[TASKBAR]" not in log, log
    live.go("settings")
    live.click("stab-appearance")
    normal = height()

    live.send("resize 1920 1000")
    about(122 / 112, normal)
    choose("uiScale", "125%")
    about(125 / 112, normal)
    live.shot("1_wide_125")
    live.send("resize 1280 820")
    about(125 / 112, normal)
    choose("uiScale", "Auto")
    about(1, normal)
    print("ok  the size follows the window and the setting")

    def row_height(size: str) -> float:
        live.go("settings")
        choose("rowSize", size)
        live.go("downloads")
        row = next(e for e in live.find("role:treeitem") if "slow.bin" in (e["label"] or ""))
        return row["bounds"]["height"]

    heights = [row_height(size) for size in ("small", "large", "medium")]
    assert heights[0] < heights[2] < heights[1], heights
    live.go("settings")
    choose("fontFamily", "JetBrains Mono")
    live.shot("2_mono_font")
    choose("fontFamily", "system-ui")

    choose("colorMode", "light")
    live.wait("Light is Daylight", lambda: saved("themeName") == "daylight")
    live.shot("3_light")
    choose("colorMode", "system")
    live.wait("Match Windows is a theme", lambda: saved("themeName") == "system")
    live.shot("4_like_windows")
    with Image.open(OUT_DIR / f"live_{live.page}_4_like_windows.png") as picture:
        light = mean_luma(picture) > 128
    assert light == windows_is_light(), "it does not look like Windows"
    print("ok  drawn like Windows:", "light" if light else "dark")
    live.click("menu-view")
    live.shot("5_menu")
    live.send("key escape")

    live.send('scroll id:"settings-scroll-body" 0 -400')
    live.send("wait 300")
    live.click("sel-language")
    live.wait("the search box of the list", lambda: live.find('id:"language-search"'))
    live.send('type "german"')
    live.wait("only German is left", lambda: live.find('id:"opt-de"') and not live.find('id:"opt-fr"'))
    live.shot("5b_language_search")
    live.click("opt-de")
    live.wait("Settings speaks German", lambda: live.label("stab-appearance") == "Darstellung" or live.label("stab-general") == "Allgemein")
    live.shot("6_german")
    live.click("stab-general")
    live.shot("7_german_general")
    live.click("stab-appearance")
    choose("language", "en")

    live.send("key ctrl-=")
    zoomed = height()
    assert zoomed > normal * 1.05, (zoomed, normal)
    live.restart()
    live.ready()
    live.go("settings")
    live.wait("the zoom is kept", lambda: abs(height() - zoomed) < 0.5)
    kept = json.loads((live.folder / "zoom.json").read_text(encoding="utf-8"))
    assert kept["zoom"] > 100, kept

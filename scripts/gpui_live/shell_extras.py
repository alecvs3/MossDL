"""The menu on empty space, "What's new" after an update, the look kept for the first frame, and memory given back when hidden."""

import json
import os
import subprocess

import psutil
from PIL import Image

from verify_gpui_ui import GpuiDriverSession, mean_luma

from .background import WM_CLOSE, user32, windows
from .session import Live


def luma(ui: GpuiDriverSession, name: str) -> float:
    return mean_luma(Image.open(ui.screenshot(f"live_shell_extras_{name}.png")))


def check(live: Live) -> None:
    wait, click = live.wait, live.click
    opened, kept = live.folder / "opened.txt", live.folder / "appearance.json"
    os.environ["MOSSDL_DRIVER_OPENED"] = str(opened)
    live.restart()
    live.ready()
    general = lambda: live.setting("ui_settings")["general"]
    wait("a first start only notes the version", lambda: general().get("lastSeenTourVersion"))
    version = general()["lastSeenTourVersion"]
    assert not live.shown('id:"news-text"')

    live.send("click 700 650 right")
    live.send("frame 2")
    live.shot("1_page_menu")
    click("page-add-url")
    wait("the page menu adds links", lambda: live.shown('id:"add-url-submit"'))
    live.send("key escape")
    live.go("explore")
    live.send("click 700 650 right")
    live.send("frame 2")
    click("page-go-downloads")
    wait("and goes to a page", lambda: live.shown('id:"toolbar"') and not live.shown('id:"page-menu"'))

    live.go("settings")
    click("stab-appearance")
    dark = luma(live.ui, "2_dark")
    click("menu-view")
    click("mi-view-toggle-theme")
    wait("the look is kept for the next start", lambda: kept.exists() and json.loads(kept.read_text(encoding="utf-8")).get("themeName") == "daylight")
    live.ui.close()

    # The window for a crash never has an engine, so only the kept look can make it light.
    report = live.folder / "logs" / "crash-report.txt"
    report.write_text("Message: a check", encoding="utf-8")
    alone = GpuiDriverSession(live.exe, data_dir=live.folder, size="640x520", extra=["--crash-report", str(report)])
    try:
        light = luma(alone, "3_without_engine")
    finally:
        alone.close()
    assert light > dark + 80, f"dark without the engine: {light:.0f}, dark is {dark:.0f}"
    print("ok  the look of the last run is there before any engine", flush=True)

    # An older version ran last.
    from engine.db import TaskStore

    store = TaskStore(live.folder / "downloads.sqlite3")
    settings = store.get_setting("ui_settings")
    settings["general"]["lastSeenTourVersion"] = "0.4.0"
    store.set_setting("ui_settings", settings)
    store.db.close()
    live.open()
    live.ready()
    wait("an update is told", lambda: live.shown('id:"news-text"'))
    assert version in live.label("news-text"), live.label("news-text")
    live.shot("4_news")
    click("news-open")
    wait("its page opens, and the banner goes", lambda: "browse https://github.com/" in opened.read_text(encoding="utf-8") and not live.shown('id:"news-text"'))
    wait("it is told once", lambda: general()["lastSeenTourVersion"] == version)

    program, window = psutil.Process(live.ui.proc.pid), windows(live.ui.proc.pid)["MossDL"]
    before = program.memory_info().rss
    user32.PostMessageW(window, WM_CLOSE, 0, 0)
    wait("closing hides it", lambda: not user32.IsWindowVisible(window))
    wait("hidden for a while, it gives memory back", lambda: program.memory_info().rss < before / 2, 50)
    print(f"    {before >> 20} MB became {program.memory_info().rss >> 20} MB", flush=True)
    subprocess.run([str(live.exe), "--data-dir", str(live.folder)], timeout=20, check=True, capture_output=True)
    wait("and still works when it is shown again", lambda: user32.IsWindowVisible(window) and live.shown('id:"nav-downloads"'))
    live.go("history")

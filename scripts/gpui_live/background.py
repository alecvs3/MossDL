"""Life in the tray: closing hides the window, the tray menu works meanwhile, and links from the browser wait for a yes."""

import ctypes
import json
import subprocess
from ctypes import wintypes

from .second_start import Extension
from .server import BODY
from .session import Live

user32 = ctypes.windll.user32
user32.DefWindowProcW.argtypes = user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
WM_CLOSE, WM_COMMAND = 0x10, 0x111
# Command ids in the order of the menu; the lines between groups count too (muda counts from 1000).
MENU = {name: 1000 + at for at, name in enumerate(["show", "add", "-", "pause", "resume", "-", "folder", "explore", "history", "settings", "-", "quit"])}


def windows(pid: int) -> dict[str, int]:
    """This program's top windows by class name or title."""
    found: dict[str, int] = {}

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def look(hwnd: int, _: int) -> bool:
        owner, text = wintypes.DWORD(), ctypes.create_unicode_buffer(200)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid:
            user32.GetClassNameW(hwnd, text, 200)
            found[text.value] = hwnd
            user32.GetWindowTextW(hwnd, text, 200)
            if text.value:
                found[text.value] = hwnd
        return True

    user32.EnumWindows(look, 0)
    return found


def capture(live: Live, extension: Extension, batch: str, *names: str) -> None:
    page = f"{live.base}/page?from=browser"
    links = [{"url": f"{live.base}/{name}", "filename": name, "size": len(BODY), "referrer": page, "confidence": 0.9} for name in names]
    answer = extension.ask({
        "version": "browser-capture/1", "type": "candidate_batch", "request_id": f"r-{batch}", "batch_id": batch, "session_ref": "s1",
        "origin": {"extension_origin": "moz-extension://check", "page_origin": live.base}, "page": {"url": page}, "candidates": links,
    })
    assert answer["type"] == "ack", answer


def check(live: Live) -> None:
    live.ready()
    own = windows(live.ui.proc.pid)
    window, tray = own["MossDL"], own["tray_icon_app"]

    def visible() -> bool:
        return bool(user32.IsWindowVisible(window))

    # The off-screen window is brought back by a second start, because the tray's "Open" would take the keyboard.
    user32.PostMessageW(window, WM_CLOSE, 0, 0)
    live.wait("closing hides the window and the app stays", lambda: not visible() and live.ui.proc.poll() is None)

    subprocess.run([str(live.exe), "--data-dir", str(live.folder)], timeout=20, check=True, capture_output=True)
    live.wait("a second start shows it again", visible)

    live.add("slow/tray.bin")
    live.wait("a download runs", live.state("tray.bin", "downloading"), 30)
    user32.PostMessageW(tray, WM_COMMAND, MENU["pause"], 0)
    live.wait("Pause all in the tray menu pauses it", live.state("tray.bin", "paused"))
    user32.PostMessageW(tray, WM_COMMAND, MENU["resume"], 0)
    live.wait("Resume all goes on to the end", live.state("tray.bin", "completed"), 60)

    extension = Extension(live)
    hello = extension.ask({"version": "browser-capture/1", "type": "hello", "request_id": "h", "session_ref": "s1", "capabilities": [],
                           "origin": {"extension_origin": "moz-extension://check", "page_origin": live.base}})
    assert hello["type"] == "hello_ack", hello
    capture(live, extension, "one", "one.bin")
    live.wait("one captured link opens the Add window", lambda: live.shown('id:"add-url-submit"'))
    live.checked()
    live.click("add-url-submit")
    live.wait("it downloads", live.state("one.bin", "completed"), 40)
    context = json.loads(live.tasks()["one.bin"]["browser_context_json"] or "{}")
    assert context.get("page_url", "").startswith(f"{live.base}/page"), context
    batches = lambda: {row["batch_id"]: row["state"] for row in live.rows("SELECT batch_id, state FROM capture_batches")}
    live.wait("the engine marks it as taken", lambda: batches()["one"] == "imported")

    capture(live, extension, "two", "left.bin", "right.bin")
    live.wait("several links wait in a banner", lambda: live.shown('id:"capture-text"') and not live.shown('id:"add-url-submit"'))
    live.shot("1_banner")
    live.click("capture-review")
    live.wait("Review puts them in the Add window", lambda: live.shown('id:"add-url-submit"'))
    live.checked()
    live.shot("2_review")
    live.send("key escape")
    live.wait("closing it keeps the banner", lambda: live.shown('id:"capture-text"'))
    live.click("capture-dismiss")
    live.wait("Dismiss removes it", lambda: batches()["two"] == "dismissed" and not live.shown('id:"capture-text"'))
    assert "left.bin" not in live.tasks(), "a dismissed link was added"

    live.go("settings")
    user32.PostMessageW(tray, WM_COMMAND, MENU["quit"], 0)
    live.ui.proc.wait(20)
    print("ok  Quit in the tray menu ends the app", flush=True)
    live.open()
    live.ready()

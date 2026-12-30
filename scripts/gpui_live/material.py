"""Asks Windows what is behind the window: Mica or Acrylic, in the dark or light of MossDL's own theme. Windows only."""

import ctypes
from ctypes import wintypes

from .session import Live

DARK, BACKDROP = 20, 38  # DWMWA_USE_IMMERSIVE_DARK_MODE, DWMWA_SYSTEMBACKDROP_TYPE
MICA, ACRYLIC = 2, 3


def window_of(pid: int) -> int:
    user32, found = ctypes.windll.user32, []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def look(hwnd: int, _: int) -> bool:
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd):
            found.append(hwnd)
        return True

    user32.EnumWindows(look, 0)
    return found[0]


def check(live: Live) -> None:
    def shown(attribute: int) -> int:
        value = ctypes.c_int(-1)
        ctypes.windll.dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), attribute, ctypes.byref(value), 4)
        return value.value

    def expect(what: str, material: int, dark: int) -> None:
        live.wait(what, lambda: (shown(BACKDROP), shown(DARK)) == (material, dark), 5.0)

    live.ready()
    hwnd = window_of(live.ui.proc.pid)
    expect("dark Mica at the start", MICA, 1)
    live.go("settings")
    live.click("stab-appearance")
    live.click("theme-card-daylight")
    expect("light Mica with Daylight", MICA, 0)
    live.click("sw-acrylic")
    expect("light Acrylic", ACRYLIC, 0)
    live.click("theme-card-midnight")
    expect("dark Acrylic with Midnight", ACRYLIC, 1)

"""IDM window inspection on the operator's desktop and the isolation desktop, by pid.

Control texts are read only for Static/Button controls, and never from the registration
form, so licence data is neither read nor logged. Messages use a timeout: a hung IDM
cannot hang the harness. Nothing is ever typed, and "Continue" is never pressed.

Seen on 6.43 b19: trial-over notice then registration form (unregistered only); per-file
progress window and "Download complete" for ``/n /d``; none of those for queued files with
ComplDlgShowing=0; "Internet Download Manager" [Continue][Cancel] = administrator
permission prompt when a queued file's folder is protected (Continue would raise UAC).
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as w
import sys
import time

import psutil

from .. import isolation

TRIAL_OVER = "Trial period is over"
ADMIN_PROMPT = "administrator permissions"
REGISTRATION = "Registration"
BM_CLICK, WM_COMMAND, CMD_EXIT = 0x00F5, 0x0111, 32772  # 32772 = Tasks > Exit
INPUT_INDICATOR = "UAC"  # Windows input-indicator classes on a non-default desktop

if sys.platform == "win32":
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    _ENUM = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    user32.SendMessageTimeoutW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM, w.UINT, w.UINT,
                                           ctypes.POINTER(ctypes.c_size_t)]
    user32.PostMessageW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
    user32.OpenDesktopW.restype = w.HANDLE
    user32.CloseDesktop.argtypes = [w.HANDLE]
    user32.EnumDesktopWindows.argtypes = [w.HANDLE, _ENUM, w.LPARAM]
    user32.GetMenu.argtypes, user32.GetMenu.restype = [w.HWND], w.HMENU


def _text(hwnd: int) -> str:
    buffer, got = ctypes.create_unicode_buffer(512), ctypes.c_size_t()
    ok = user32.SendMessageTimeoutW(hwnd, 0x000D, 512, ctypes.addressof(buffer), 2, 500, ctypes.byref(got))
    return buffer.value if ok else ""  # WM_GETTEXT; "" when the window is gone or not answering


def _class(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(128)
    user32.GetClassNameW(hwnd, buffer, 128)
    return buffer.value


def _children(hwnd: int) -> list[int]:
    found: list[int] = []
    user32.EnumChildWindows(hwnd, _ENUM(lambda child, _l: found.append(child) or True), 0)
    return found


def _top_windows(pids: list[int]) -> list[tuple[int, int]]:
    """(hwnd, pid) of top-level windows of ``pids``, visible or not, on both desktops."""
    tops: list[int] = []
    collect = _ENUM(lambda hwnd, _l: tops.append(hwnd) or True)
    user32.EnumWindows(collect, 0)
    name = isolation.settings().get("desktop")
    handle = user32.OpenDesktopW(name, 0, False, 0x0001 | 0x0040) if name else None  # READOBJECTS | ENUMERATE
    if name and not handle and ctypes.get_last_error() != 2:  # 2: not created yet, so it has no windows
        raise OSError(ctypes.get_last_error(), f"OpenDesktopW({name}) failed")
    if handle:
        try:
            user32.EnumDesktopWindows(handle, collect, 0)
        finally:
            user32.CloseDesktop(handle)
    found = []
    for hwnd in dict.fromkeys(tops):
        pid = w.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids:
            found.append((hwnd, pid.value))
    return found


def dialogs(pids: list[int]) -> list[dict]:
    """Visible top-level windows of ``pids`` (input indicators excluded) with safe control texts."""
    found: list[dict] = []
    for hwnd, pid in _top_windows(pids) if pids else []:
        kind = _class(hwnd)
        if not user32.IsWindowVisible(hwnd) or kind.startswith(INPUT_INDICATOR):
            continue
        title = _text(hwnd)
        controls = [(child, _class(child)) for child in _children(hwnd)]
        found.append({"hwnd": hwnd, "pid": pid, "title": title, "class": kind, "controls": [
            (child, cls, _text(child) if cls == "Button" or (cls == "Static" and REGISTRATION not in title) else "")
            for child, cls in controls if cls in ("Button", "Static")]})
    return found


def operator_titles(pids: list[int]) -> list[str]:
    """Titles of visible IDM windows on the operator's own desktop: must be empty."""
    tops: list[int] = []
    user32.EnumWindows(_ENUM(lambda hwnd, _l: tops.append(hwnd) or True), 0)
    return [item["title"] or item["class"] for item in dialogs(pids) if item["hwnd"] in tops]


def _has(item: dict, phrase: str) -> bool:
    return any(phrase in text for _h, _c, text in item["controls"])


def blocker(found: list[dict]) -> str | None:
    """Why IDM cannot go on unattended, or None."""
    for item in found:
        if _has(item, TRIAL_OVER) or REGISTRATION in item["title"]:
            return "IDM asks for registration"
        if _has(item, ADMIN_PROMPT):
            return "IDM asks for administrator permission to save a file"
    return None


def decline(pids: list[int], timeout_s: float = 15.0) -> None:
    """Close registration/permission prompts with Cancel (OK on the notice) until IDM settles."""
    deadline = time.time() + timeout_s
    while time.time() < deadline and any(psutil.pid_exists(pid) for pid in pids):
        found = dialogs(pids)
        if blocker(found) is None:
            return
        for item in found:
            labels = ("OK",) if _has(item, TRIAL_OVER) else ("&Cancel", "Cancel")
            for hwnd, cls, text in item["controls"]:
                if blocker([item]) and cls == "Button" and text in labels:
                    user32.PostMessageW(hwnd, BM_CLICK, 0, 0)
        time.sleep(0.5)  # the next prompt opens only after the previous one closes


def main_window(pids: list[int]) -> int | None:
    """IDM's main window (hidden after /onboot): the one with a menu. None until it is up."""
    return next((hwnd for hwnd, _pid in _top_windows(pids) if user32.GetMenu(hwnd)), None) if pids else None


def request_exit(pids: list[int]) -> bool:
    hwnd = main_window(pids)
    return bool(hwnd and user32.PostMessageW(hwnd, WM_COMMAND, CMD_EXIT, 0))

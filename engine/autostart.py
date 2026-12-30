from __future__ import annotations

import os
import sys
from pathlib import Path

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
VALUE_NAME = "TransferManagerClipboardWatcher"
APP_VALUE_NAME = "TransferManager"


def _xdg_autostart_dir() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if xdg:
        return Path(xdg) / "autostart"
    return Path.home() / ".config" / "autostart"


def _desktop_filename(value_name: str) -> str:
    slug = "".join(ch for ch in value_name if ch.isascii() and (ch.isalnum() or ch in "-_"))
    return f"{(slug or 'mossdl').lower()}.desktop"


def _display_name(value_name: str) -> str:
    return "MossDL Clipboard Watcher" if value_name == VALUE_NAME else "MossDL"


def _default_command(data_dir: str | Path | None) -> str:
    root = str(Path(data_dir or Path.cwd()).resolve())
    return f'"{sys.executable}" -m engine.service "{root}"'


def _get_linux_autostart(value_name: str) -> dict[str, object]:
    path = _xdg_autostart_dir() / _desktop_filename(value_name)
    try:
        content = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {"enabled": False, "supported": True, "command": None}
    command: str | None = None
    disabled = False
    for line in content.splitlines():
        stripped = line.strip()
        if stripped.startswith("Exec="):
            command = stripped[len("Exec="):].strip()
        elif stripped.lower() in {"hidden=true", "x-gnome-autostart-enabled=false"}:
            disabled = True
    enabled = bool(command) and not disabled
    return {"enabled": enabled, "supported": True, "command": command if enabled else None}


def _set_linux_autostart(enabled: bool, *, command: str | None = None,
                         data_dir: str | Path | None = None,
                         value_name: str = VALUE_NAME) -> dict[str, object]:
    autostart_dir = _xdg_autostart_dir()
    path = autostart_dir / _desktop_filename(value_name)
    if enabled:
        exec_cmd = (command or "").strip() or _default_command(data_dir)
        autostart_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Version=1.0\n"
            f"Name={_display_name(value_name)}\n"
            f"Exec={exec_cmd}\n"
            "Terminal=false\n"
            "X-GNOME-Autostart-enabled=true\n",
            encoding="utf-8",
        )
    else:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
    return _get_linux_autostart(value_name)


def set_user_autostart(enabled: bool, *, command: str | None = None, data_dir: str | Path | None = None,
                       value_name: str = VALUE_NAME) -> dict[str, object]:
    """Register only the current user startup value, never a machine-wide entry."""
    if sys.platform.startswith("linux"):
        return _set_linux_autostart(enabled, command=command, data_dir=data_dir, value_name=value_name)
    if os.name != "nt":
        return {"enabled": False, "supported": False, "reason": "unsupported_os"}
    import winreg

    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE) as key:
        if enabled:
            if not command:
                command = _default_command(data_dir)
            winreg.SetValueEx(key, value_name, 0, winreg.REG_SZ, command)
        else:
            try:
                winreg.DeleteValue(key, value_name)
            except FileNotFoundError:
                pass
        try:
            current = winreg.QueryValueEx(key, value_name)[0]
        except FileNotFoundError:
            current = None
    return {"enabled": bool(current), "supported": True, "command": current}


def get_user_autostart(value_name: str = VALUE_NAME) -> dict[str, object]:
    if sys.platform.startswith("linux"):
        return _get_linux_autostart(value_name)
    if os.name != "nt":
        return {"enabled": False, "supported": False, "command": None}
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_QUERY_VALUE) as key:
            command = winreg.QueryValueEx(key, value_name)[0]
    except FileNotFoundError:
        command = None
    return {"enabled": bool(command), "supported": True, "command": command}

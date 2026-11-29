"""IDM settings, main queue and download list, under HKCU\\Software\\DownloadManager.

IDM reads all of this at start-up, so it is written only while IDM is NOT running. The
operator's originals go to a JSON backup first and are restored after every trial; after a
crashed run the next ``check``/``apply`` restores them.

Only named values are read. The key also holds the operator's registration data: never
enumerate, export or log its values.

Established on 6.43 b19 (2026-11-28) by changing options in the UI and reading back:
  MaxConnectionsNumber   Options > Connection > Default max. conn. number. Absent = 8.
                         Written 2 -> the server saw 2 connections; 16 -> the UI showed 16.
  ComplDlgShowing        Show download complete dialog (0 = off). Absent = on.
  Scheduler\\s_1.dt       DWORD at offset 4 = main queue "Download N files at the same time"
                         (4 here). ``Queue\\FilesAtTheSameTime`` is only a mirror: writing it
                         alone changed nothing in the UI.
  Scheduler\\q_1.dt       main queue: space-separated entry ids; ``Queue\\Queue`` mirrors it.
  bUseSpeedLimiter       NOT used: set to 1 it neither throttled nor changed the menu.

``/s`` starts the operator's own queued downloads too, so they are held out of the main
queue during a trial (one needed admin rights to save, which raised a blocking prompt).
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

if sys.platform == "win32":
    import winreg

ROOT = r"Software\DownloadManager"
BACKUP = Path(tempfile.gettempdir()) / "mossdl-bench" / "idm-settings-backup.json"
VERIFIED = {"MonitorUrlClipboard": True, "MaxConnectionsNumber": True, "ComplDlgShowing": True, "s_1.dt": True}
CONNECTION_CHOICES = (1, 2, 4, 8, 16, 24, 32)  # 7 entries in the UI; 8 and 16 confirmed at their positions
DEFAULT_CONNECTIONS, DEFAULT_QUEUE_SLOTS = 8, 4
MAIN_QUEUE_ID = 1


def desired(policy: str, connections: int | None) -> dict[str, int | None]:
    """Values for a policy; None deletes the value, i.e. IDM's built-in default."""
    if policy != "equalized" or not connections:
        wanted = None
    elif connections in CONNECTION_CHOICES:
        wanted = connections
    else:
        raise ValueError(f"IDM offers {CONNECTION_CHOICES} connections, not {connections}")
    return {"MonitorUrlClipboard": 0, "ComplDlgShowing": 0, "MaxConnectionsNumber": wanted}


def slots(policy: str, max_concurrent: int | None) -> int:
    return max_concurrent if policy == "equalized" and max_concurrent else DEFAULT_QUEUE_SLOTS


def read(name: str, sub: str = "") -> tuple[object, int] | None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, f"{ROOT}\\{sub}" if sub else ROOT) as key:
            return winreg.QueryValueEx(key, name)
    except FileNotFoundError:
        return None  # value never written: IDM uses its built-in default


def write(name: str, value: object, kind: int, sub: str = "") -> None:
    path = f"{ROOT}\\{sub}" if sub else ROOT
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
        if value is not None:
            winreg.SetValueEx(key, name, 0, kind, value)
        elif read(name, sub) is not None:
            winreg.DeleteValue(key, name)


def temp_path() -> Path:
    found = read("TempPath")
    return Path(str(found[0])) if found else Path.home() / "AppData" / "Roaming" / "IDM"


def entry_ids() -> list[str]:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, ROOT) as root:
        names = [winreg.EnumKey(root, i) for i in range(winreg.QueryInfoKey(root)[0])]
    return [name for name in names if name.isdigit()]


def restore() -> list[str]:
    """Put back the operator's state from the on-disk backup; [] when there is none."""
    if not BACKUP.is_file():
        return []
    saved = json.loads(BACKUP.read_text(encoding="utf-8"))
    for name, original in saved["values"].items():
        value, kind = original or (None, winreg.REG_DWORD)
        write(name, value, kind)
    for name, data in saved["scheduler"].items():
        (temp_path() / "Scheduler" / name).write_bytes(bytes.fromhex(data))
    if saved["queue"]:
        write("Queue", saved["queue"][0], saved["queue"][1], "Queue")
    for entry in saved["held"]:
        if entry in entry_ids():
            write("queueID", MAIN_QUEUE_ID, winreg.REG_DWORD, entry)
        else:
            print(f"[idm] held queue entry {entry} no longer exists; cannot put it back", flush=True)
    BACKUP.unlink()
    return [*saved["values"], *saved["scheduler"], *(f"entry {e}" for e in saved["held"])]


def apply(values: dict[str, int | None], queue_slots: int) -> None:
    """Back up, then write the settings, the queue size, and hold the operator's queue."""
    restore()
    scheduler = temp_path() / "Scheduler"
    held = [e for e in entry_ids() if (read("queueID", e) or (0,))[0] == MAIN_QUEUE_ID]
    saved = {"values": {name: read(name) for name in values}, "queue": read("Queue", "Queue"), "held": held,
             "scheduler": {p.name: p.read_bytes().hex() for p in scheduler.glob("*.dt")}}
    BACKUP.parent.mkdir(parents=True, exist_ok=True)
    BACKUP.write_text(json.dumps(saved), encoding="utf-8")
    for name, value in values.items():
        write(name, value, winreg.REG_DWORD)
    settings = scheduler / "s_1.dt"
    data = bytearray(settings.read_bytes())
    data[4:8] = queue_slots.to_bytes(4, "little")
    settings.write_bytes(bytes(data))
    (scheduler / "q_1.dt").write_bytes(b"")
    if saved["queue"]:
        write("Queue", "", saved["queue"][1], "Queue")
    for entry in held:
        write("queueID", 0, winreg.REG_DWORD, entry)


def remove_entries(urls: set[str]) -> list[str]:
    """Delete list entries whose Url0 is one of ``urls`` and their part folders (IDM stopped)."""
    removed: list[str] = []
    dwnl_root = (temp_path() / "DwnlData").resolve()
    for entry in entry_ids():
        if (read("Url0", entry) or ("",))[0] not in urls:
            continue
        part_dir = Path(str((read("LocalPath", entry) or ("",))[0])).resolve()
        _delete_tree(f"{ROOT}\\{entry}")
        if dwnl_root in part_dir.parents and part_dir.exists():
            shutil.rmtree(part_dir)
        removed.append(entry)
    return removed


def _delete_tree(path: str) -> None:
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
        subkeys = [winreg.EnumKey(key, i) for i in range(winreg.QueryInfoKey(key)[0])]
    for sub in subkeys:
        _delete_tree(f"{path}\\{sub}")
    winreg.DeleteKey(winreg.HKEY_CURRENT_USER, path)

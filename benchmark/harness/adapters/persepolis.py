"""Persepolis Download Manager 5.x adapter, driven through its own plugin hand-off.

Verified against the installed 5.2.0 (onefile build) and github.com/persepolisdm/persepolis tag 5.2.0:
  * HTTP downloads run in its own Python engine (persepolis_lib_prime.py), not aria2,
    so there is no RPC. Default 64 connections; ranges are required.
  * ``--link URL --name NAME`` (scripts/persepolis.py) only inserts a 'new' row into
    ``persepolis_tmp/plugins.db`` and touches ``persepolis_tmp/persepolis-plugin-ready``;
    the running app polls for that file every 0.2 s (CheckingThread). The browser
    extension's native host does the same. The onefile exe needs ~4.8 s to start per
    call, so by default the adapter writes the row and touches the file itself
    (``submit=db``); ``--opt persepolis.submit=cli`` runs the exe per link instead.
  * With ``settings/dont-show-addlinkwindow = yes`` exactly one new row per poll starts
    at once with ``settings/connections`` into ``settings/download_path``, both read live
    from HKCU\\Software\\persepolis_download_manager\\persepolis\\settings. Two rows in one
    poll open the queue dialog, so each submission waits until the app marks its row 'old'.
  * The first launch writes every default (and browser native-messaging manifests); a
    launch with no ``version/version`` value would overwrite our settings, so ``prepare``
    lets a first launch finish before writing them.
  * Other windows, all turned off here: Add Link, progress window per download
    (``show-progress``), after-download dialog, sounds. Toasts need the tray icon, which
    does not exist on the isolation desktop. "Added before" needs a URL already in the
    list; the list is cleared between trials and each URL gets a unique ignored query.
  * In-flight files: final name plus ``<name>.persepolis`` control file (TEMP_SUFFIXES).
  * Known 5.2.0 engine bug (probed 2026-11-28): part threads start 0.1 s apart and
    checkDownloadProgress only sets 'complete' inside its loop. When every thread is done
    before that loop starts (any file faster than ~0.1 s x threads, e.g. loopback/LAN),
    the download is marked 'error' with all bytes on disk and the control file left
    behind. ``poll`` reports this as a failure with that diagnosis; it is not masked.
"""

from __future__ import annotations

import atexit
import json
import os
import sqlite3
import time
import uuid
import winreg
from pathlib import Path

import psutil

from .. import isolation
from .base import Adapter, Job, Unavailable

DEFAULT_EXE = Path(r"C:\Program Files\Persepolis Download Manager\Persepolis Download Manager.exe")
ROOT_KEY = r"Software\persepolis_download_manager\persepolis"
SETTINGS_KEY = ROOT_KEY + r"\settings"
CONFIG = Path(os.environ.get("LOCALAPPDATA", "")) / "persepolis_download_manager"
TMP = CONFIG / "persepolis_tmp"
READY = TMP / "persepolis-plugin-ready"
REQUIRED = {"dont-show-addlinkwindow": "yes", "subfolder": "no", "after-dialog": "no",
            "show-progress": "no", "sound": "no"}
DEFAULT_CONNECTIONS = 64  # useful_tools.returnDefaultSettings()
MAX_CONNECTIONS = 64      # Preferences spin box limit
STARTUP_TIMEOUT_S = 90
HANDOFF_TIMEOUT_S = 30


def _query(name: str, key: str = SETTINGS_KEY) -> tuple[object, int] | None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            return winreg.QueryValueEx(handle, name)
    except OSError:
        return None


def _read(name: str) -> str | None:
    found = _query(name)
    return None if found is None else str(found[0])


def _set(name: str, value: object, kind: int = winreg.REG_SZ) -> None:
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, SETTINGS_KEY) as handle:
        winreg.SetValueEx(handle, name, 0, kind, value)


def _unset(name: str) -> None:
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, SETTINGS_KEY) as handle:
        try:
            winreg.DeleteValue(handle, name)
        except FileNotFoundError:
            pass  # value was absent before we wrote it; absent again is the original state


def _wait(predicate, timeout_s: float, what: str) -> None:
    deadline = time.monotonic() + timeout_s
    while not predicate():
        if time.monotonic() > deadline:
            raise RuntimeError(f"Persepolis: timed out after {timeout_s:.0f}s waiting for {what}")
        time.sleep(0.05)


def _db(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(path, timeout=10)


def _parts_complete(control: Path) -> bool:
    """True when a .persepolis control file says every part finished."""
    try:
        data = json.loads(control.read_text(encoding="utf-8"))
        parts = data["download_infromation_list"][:data["number_of_parts"]]  # sic, upstream key
    except (OSError, ValueError, KeyError, TypeError):
        return False  # missing/partial control file: not evidence of the race
    return all(part[2] == "complete" for part in parts)


def _new_rows() -> int:
    with _db(TMP / "plugins.db") as con:
        return con.execute("SELECT count(*) FROM plugins_db_table WHERE status = 'new'").fetchone()[0]


class PersepolisAdapter(Adapter):
    name = "persepolis"
    display_name = "Persepolis Download Manager"
    automation = "cli"
    process_names = ["Persepolis Download Manager.exe"]

    def __init__(self, options: dict | None = None) -> None:
        super().__init__(options)
        self.exe = Path(self.options.get("exe") or DEFAULT_EXE)
        self.submit = self.options.get("submit", "db")
        self._backup: dict[str, tuple[object, int] | None] | None = None
        self._expected = 0
        self._dest = Path()

    def check(self) -> None:
        if not self.exe.is_file():
            raise Unavailable(f"Persepolis not found at {self.exe}; pass --opt persepolis.exe=<path>")
        if self.submit not in ("db", "cli"):
            raise Unavailable(f"persepolis.submit must be 'db' or 'cli', not {self.submit!r}")

    def version(self) -> str | None:
        return self.options.get("version") or (str(v[0]) if (v := _query("version", ROOT_KEY + r"\version")) else None)

    def unsupported_reason(self, job: Job) -> str | None:
        if job.kind == "hls":
            return "Persepolis hands HLS to yt-dlp via Video Finder; not driveable through the plugin hand-off"
        return None

    def _connections(self, job: Job) -> int:
        if job.policy == "equalized" and job.connections:
            return min(job.connections, MAX_CONNECTIONS)
        return DEFAULT_CONNECTIONS

    def applied_settings(self, job: Job) -> dict:
        return {"connections": self._connections(job),
                "max_concurrent": "unlimited (Single Downloads category)",
                "submission": "plugins.db row + plugin-ready file, one per poll" if self.submit == "db"
                              else "Persepolis exe --link/--name per file, one per poll",
                "settings": {**REQUIRED, "download_path": "<trial dest>"},
                "confirmed_by": "adapter (registry)"}

    # -- app lifecycle -------------------------------------------------------
    def _running(self) -> bool:
        return any((p.info.get("name") or "") in self.process_names for p in psutil.process_iter(["name"]))

    def _launch(self) -> None:
        proc = isolation.launch([str(self.exe), "--tray"])
        self._pids = [proc.pid]
        # The poller deletes the ready file; with no 'new' rows that is a no-op request.
        _wait(TMP.is_dir, STARTUP_TIMEOUT_S, f"{TMP} to be created")
        READY.touch()
        _wait(lambda: not READY.exists(), STARTUP_TIMEOUT_S, "the plugin poller to start")

    def _stop(self) -> None:
        self.kill()
        self._pids = []
        if READY.exists():
            READY.unlink()

    def _clear_list(self) -> None:
        """PersepolisDB.resetDataBase(), done while the app is stopped."""
        if (CONFIG / "persepolis.db").exists():
            with _db(CONFIG / "persepolis.db") as con:
                con.execute("UPDATE category_db_table SET gid_list = '[]'")
                con.execute("DELETE FROM category_db_table WHERE category NOT IN "
                            "('All Downloads', 'Single Downloads', 'Scheduled Downloads')")
                con.execute("DELETE FROM download_db_table")
                con.execute("DELETE FROM addlink_db_table")
        if (TMP / "plugins.db").exists():
            with _db(TMP / "plugins.db") as con:
                con.execute("DELETE FROM plugins_db_table")

    def _apply(self, job: Job) -> None:
        wanted: dict[str, tuple[object, int]] = {k: (v, winreg.REG_SZ) for k, v in REQUIRED.items()}
        wanted["download_path"] = (str(job.dest), winreg.REG_SZ)
        wanted["connections"] = (self._connections(job), winreg.REG_DWORD)
        if self._backup is None:
            self._backup = {name: _query(name) for name in wanted}
            atexit.register(self._restore)
        for name, (value, kind) in wanted.items():
            _set(name, value, kind)

    def _restore(self) -> None:
        for name, original in (self._backup or {}).items():
            if original is None:
                _unset(name)
            else:
                _set(name, original[0], original[1])

    # -- driving -------------------------------------------------------------
    def prepare(self, job: Job) -> None:
        job.dest.mkdir(parents=True, exist_ok=True)
        if self._running():
            self._stop()  # unknown list/settings state; start from a known one
        if _query("version", ROOT_KEY + r"\version") is None:
            self._launch()  # first run writes all defaults; ours must come after
            self._stop()
        self._clear_list()
        self._apply(job)
        self._launch()
        self._expected = len(job.files)
        self._dest = job.dest

    def start(self, job: Job) -> None:
        for spec in job.files:
            url = f"{spec.url}{'&' if '?' in spec.url else '?'}bench={uuid.uuid4().hex}"
            if self.submit == "cli":
                isolation.run([str(self.exe), "--link", url, "--name", spec.name], timeout=60)
            else:
                with _db(TMP / "plugins.db") as con:
                    con.execute("INSERT INTO plugins_db_table VALUES (NULL, ?, NULL, NULL, NULL, NULL, ?, 'new')",
                                (url, spec.name))
                READY.touch()
            # The app reads every 'new' row in one poll; two at once open the queue dialog.
            _wait(lambda: _new_rows() == 0, HANDOFF_TIMEOUT_S, f"Persepolis to accept {spec.name}")

    def poll(self) -> dict | None:
        try:
            with _db(CONFIG / "persepolis.db") as con:
                rows = con.execute("SELECT file_name, status FROM download_db_table").fetchall()
        except sqlite3.Error:
            return None  # app holds a write lock right now; file evidence still decides
        failed = [name for name, status in rows if status == "error"]
        if failed:
            raced = [name for name in failed if _parts_complete(self._dest / f"{name}.persepolis")]
            if raced:
                return {"failed": f"Persepolis marked {len(raced)} download(s) 'error' although every part is "
                                  f"complete on disk (5.2.0 race: all part threads finished before "
                                  f"checkDownloadProgress's loop ran, so 'complete' is never set and the "
                                  f".persepolis control file stays): {raced}"}
            return {"failed": f"Persepolis reports error for {failed} (see {CONFIG}\\errors_log_file.log)"}
        if len(rows) == self._expected and all(status == "complete" for _, status in rows):
            return {"done": True}
        return None

    def cleanup(self) -> None:
        self._stop()
        self._clear_list()
        self._restore()

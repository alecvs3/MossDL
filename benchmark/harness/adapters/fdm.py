"""Free Download Manager 6 adapter -- fully automated, no dialog, no visible window.

Found in the installed 6.36.0.7128 build (Qt ``QCommandLineParser`` help strings in
fdm.exe, verified by probe 2026-11-28, scratch/fdm/):
  fdm.exe --hidden                  "Start hidden." (tray only, no main window)
  fdm.exe --silent --url URL        "Add download without confirmation." A second
                                    instance hands the URL to the running one and
                                    exits (~0.5 s warm; it blocks until the main
                                    instance is up, ~10 s right after a cold start).
  fdm.exe --qurl URL                load replacement QML UI (not used here)
The file is saved to ``DefaultDownloadPath`` under its URL name, with no dialog.

Settings live in ``%LOCALAPPDATA%\\Softdeluxe\\Free Download Manager\\db.sqlite``,
table ``Settings(Name, Value)``; only non-default values are stored and Qt reads
booleans from "true"/"false". Per traffic-mode limits are ``<Mode>_<Setting>``
(e.g. ``High_MaxConnectionsPerServer``); the bare ``MaxConnectionsPerServer`` row is
a mirror FDM rewrites from the current mode at startup, so writing it has no effect.
High-mode defaults on 6.36: MaxConnections=200, MaxConnectionsPerServer=15,
MaxDownloads=4 (one 256 MiB download peaked at 15 server connections; with
High_MaxConnectionsPerServer=4 it peaked at 4).

FDM keeps the DB open, so ``prepare`` (untimed) stops FDM, backs up db.sqlite and
settings.ini, writes the trial's settings, and starts ``fdm.exe --hidden`` through
``isolation``. ``cleanup`` stops FDM and restores both files, which also clears
the download list. A backup left by a crashed run is restored first.
Stopping FDM is a hard kill: FDM has no quit switch. An FDM the operator started
is stopped too (its downloads resume next time it starts).
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

import psutil

from .. import isolation
from .base import Adapter, Job, Unavailable
from .idm import file_version

# The winget/per-user installer uses %LOCALAPPDATA%\Programs; the all-users one Program Files.
FDM_CANDIDATES = [Path(os.path.expandvars(r"%LOCALAPPDATA%\Programs\Softdeluxe\Free Download Manager\fdm.exe")),
                  Path(r"C:\Program Files\Softdeluxe\Free Download Manager\fdm.exe")]
DEFAULT_FDM = next((p for p in FDM_CANDIDATES if p.is_file()), FDM_CANDIDATES[0])
DATA_DIR = Path(os.path.expandvars(r"%LOCALAPPDATA%\Softdeluxe\Free Download Manager"))
STATE_FILES = ("db.sqlite", "settings.ini")
SQLITE_SIDECARS = ("db.sqlite-journal", "db.sqlite-wal", "db.sqlite-shm")
BACKUP_SUFFIX = ".mossdl-bench-backup"
HIGH_DEFAULTS = {"MaxConnections": 200, "MaxConnectionsPerServer": 15, "MaxDownloads": 4}
HANDOFF_PARALLEL = 8          # concurrent "--silent --url" hand-off processes
READY_TIMEOUT_S = 120.0

# Everything that could pop up, sound, scan, open or update during a trial.
QUIET_SETTINGS = {
    "NotifyOfAddedDownloads": "false", "NotifyOfFinishedDownloads": "false",
    "NotifyOfFailedDownloads": "false", "EnableSoundNotifications": "false",
    "AutoLaunchAntivirusForFinishedDownloads": "false",
    "LaunchExternalAppOnDownloadCompletion": "false",
    "EnableSchedulerForNewDownloads": "false",
    "CheckUpdatesAutomatically": "false", "InstallUpdatesAutomatically": "false",
    "UpdatePluginsAutomatically": "false", "ShowSpecialOffers": "false",
    "WbInterceptDownloads": "false",   # browser monitoring: no stray captures mid-trial
    "SilentModeForNewDownloads": "true",
    "CurrentTrafficUsageMode": "High",
}


def trial_settings(job: Job) -> dict[str, str]:
    """Settings rows written for this trial (FDM stopped)."""
    rows = dict(QUIET_SETTINGS, DefaultDownloadPath=job.dest.as_posix())
    if job.policy == "equalized":
        if job.connections:
            rows["High_MaxConnectionsPerServer"] = str(job.connections)
        if job.max_concurrent:
            rows["High_MaxDownloads"] = str(job.max_concurrent)
    return rows


def read_settings(db: Path) -> dict[str, str | None]:
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        return dict(con.execute("select Name, Value from Settings"))
    finally:
        con.close()


def write_settings(db: Path, rows: dict[str, str]) -> None:
    con = sqlite3.connect(str(db))
    try:
        con.executemany("insert or replace into Settings(Name, Value) values (?, ?)", rows.items())
        con.commit()
    finally:
        con.close()


class FDMAdapter(Adapter):
    name = "fdm"
    display_name = "Free Download Manager"
    automation = "cli"
    process_names = ["fdm.exe"]

    def __init__(self, options: dict | None = None) -> None:
        super().__init__(options)
        self.exe = Path(self.options.get("fdm") or DEFAULT_FDM)
        self.data_dir = Path(self.options.get("data_dir") or DATA_DIR)
        self.db = self.data_dir / "db.sqlite"

    def check(self) -> None:
        if not self.exe.is_file():
            raise Unavailable(f"fdm.exe not found at {self.exe}; pass --opt fdm.fdm=<path>")
        if not self.db.is_file():
            raise Unavailable(f"FDM database not found at {self.db}; run FDM once, or pass --opt fdm.data_dir=")

    def version(self) -> str | None:
        return self.options.get("version") or file_version(self.exe)

    def unsupported_reason(self, job: Job) -> str | None:
        if job.kind == "hls":
            return "HLS (downloadsm3u module) output naming/remux not verified for FDM 6 -- not driven"
        return None

    def applied_settings(self, job: Job) -> dict:
        # Called before prepare(): derive from the operator's DB plus what prepare will write.
        limits = self._effective_limits()
        for key, value in trial_settings(job).items():
            if key.startswith("High_"):
                limits[key[len("High_"):]] = int(value)
        return {"connections_per_server": limits["MaxConnectionsPerServer"],
                "max_concurrent": limits["MaxDownloads"], "max_connections_total": limits["MaxConnections"],
                "traffic_mode": "High", "submission": "cli --silent --url (no dialog)",
                "confirmed_by": "adapter (db.sqlite Settings, restored after each trial)"}

    # -- state files -------------------------------------------------------------------
    def _backup_path(self, name: str) -> Path:
        return self.data_dir / (name + BACKUP_SUFFIX)

    def _restore(self) -> bool:
        """Put the operator's db.sqlite/settings.ini back. FDM must be stopped."""
        if not self._backup_path("db.sqlite").exists():
            return False
        for sidecar in SQLITE_SIDECARS:  # a hot journal would be replayed onto the restored DB
            (self.data_dir / sidecar).unlink(missing_ok=True)
        for name in STATE_FILES:
            backup = self._backup_path(name)
            if backup.exists():
                os.replace(backup, self.data_dir / name)
        return True

    def _backup(self) -> None:
        for name in STATE_FILES:
            if (self.data_dir / name).exists():
                shutil.copy2(self.data_dir / name, self._backup_path(name))

    def _effective_limits(self) -> dict:
        rows = read_settings(self.db)
        return {key: int(rows.get(f"High_{key}") or default) for key, default in HIGH_DEFAULTS.items()}

    # -- process control ---------------------------------------------------------------
    def _stop(self) -> None:
        running = self._running()
        if running:
            print(f"[fdm] stopping fdm.exe (pids {running}) to edit its settings", flush=True)
        self.kill()
        self._pids = []

    def _running(self) -> list[int]:
        return [p.pid for p in psutil.process_iter(["name"]) if (p.info.get("name") or "").lower() == "fdm.exe"]

    def _launch_hidden(self) -> subprocess.Popen:
        return isolation.launch([str(self.exe), "--hidden"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _start_hidden(self) -> None:
        """Start the resident instance and return once it accepts hand-offs.

        A second instance returns only after the main one accepted its hand-off, so a
        no-op ``--hidden`` run is the readiness probe (no window, no download). If the
        probe starts before the main instance has claimed single-instance ownership
        (observed with no gap), the main one exits and the probe becomes the resident
        instance; it is adopted and probed in turn.
        """
        main = self._launch_hidden()
        deadline = time.time() + READY_TIMEOUT_S
        while time.time() < deadline:
            probe = self._launch_hidden()
            while probe.poll() is None and main.poll() is None and time.time() < deadline:
                time.sleep(0.1)  # polling two processes, bounded by the deadline
            if probe.poll() == 0 and main.poll() is None:
                self._pids = [main.pid]
                return
            if main.poll() is not None and probe.poll() is None:
                print(f"[fdm] startup race: pid {main.pid} exited {main.returncode}, "
                      f"adopting pid {probe.pid} as the resident instance", flush=True)
                main = probe
                continue
            raise RuntimeError(f"FDM startup failed: main exit {main.poll()}, probe exit {probe.poll()}")
        raise RuntimeError(f"FDM did not accept a hand-off within {READY_TIMEOUT_S:.0f}s")

    # -- driving -------------------------------------------------------------------------
    def prepare(self, job: Job) -> None:
        self._stop()
        if self._restore():
            print("[fdm] restored FDM state left by an interrupted run", flush=True)
        self._backup()
        write_settings(self.db, trial_settings(job))
        self._start_hidden()

    def start(self, job: Job) -> None:
        pending = [[str(self.exe), "--silent", "--url", spec.url] for spec in job.files]
        failures = []
        while pending:
            batch, pending = pending[:HANDOFF_PARALLEL], pending[HANDOFF_PARALLEL:]
            procs = [isolation.launch(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL) for argv in batch]
            for argv, proc in zip(batch, procs):
                code = proc.wait(timeout=READY_TIMEOUT_S)
                if code:
                    failures.append(f"{argv[-1]} -> exit {code}")
        if failures:
            raise RuntimeError(f"fdm --silent hand-off failed for {len(failures)} URL(s): {failures[:3]}")

    def relaunch(self, job: Job) -> None:
        """After kill(): start FDM hidden again; it resumes the downloads saved in its DB."""
        self._start_hidden()

    def cleanup(self) -> None:
        self._stop()
        if not self._restore():
            print("[fdm] cleanup: no backup to restore (prepare did not run)", flush=True)

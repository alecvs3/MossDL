"""Internet Download Manager adapter via IDMan.exe command-line switches.

Documented switches (internetdownloadmanager.com/support/command_line.html):
  /d URL   download a file        /p path   local save path
  /f name  local file name        /n        silent mode (no questions)
  /a       add to queue, don't start       /s  start the main queue
  /q       exit IDM after successful download   /h  hang up after download
/a /h /n /q /f /p only work together with /d.

Lifecycle (every launch goes through ``isolation``; a hidden desktop is required):
  check     IDM must not be running; start it once to find a registration prompt.
  prepare   (untimed) write the policy's settings and queue size, hold the operator's own
            main queue (idm_registry), start ``IDMan.exe /onboot`` (no visible window).
  start     ``/n /a /d URL /p DIR /f NAME`` per file, then ``/s``. The per-file CLI call
            (~0.1 s) is part of the timed run.
  cleanup   exit IDM through its menu, remove this job's entries and part folders, restore
            the operator's settings and queue.

Measured on 6.43 b19: 8 connections per file by default; without /n a "Download File Info"
dialog blocks; /n /d alone shows a progress window and "Download complete"; /n /a adds
without starting; queued files started with /s show neither. /q did not exit IDM within 2 s of
completion (completion dialog on or off), so it is not used.

Completion: IDM assembles parts under TempPath\\DwnlData and moves the file into /p at the
end, so the final name at full size means done (base.pending_files). TempPath must be on
the destination's volume; ``temp_same_volume`` records it.
"""

from __future__ import annotations

import ctypes
import subprocess
import sys
import time
from pathlib import Path

import psutil

from .. import isolation
from . import idm_dialogs, idm_registry
from .base import Adapter, Job, Unavailable

DEFAULT_IDMAN = Path(r"C:\Program Files (x86)\Internet Download Manager\IDMan.exe")


def file_version(exe: Path) -> str | None:
    """Windows FileVersion (a.b.c.d) of ``exe`` from its version resource; None if absent."""
    if sys.platform != "win32" or not exe.is_file():
        return None
    version = ctypes.windll.version
    size = version.GetFileVersionInfoSizeW(str(exe), None)
    buffer = ctypes.create_string_buffer(size)
    if not size or not version.GetFileVersionInfoW(str(exe), 0, size, buffer):
        return None
    info, length = ctypes.c_void_p(), ctypes.c_uint()
    if not version.VerQueryValueW(buffer, "\\", ctypes.byref(info), ctypes.byref(length)):
        return None
    words = ctypes.cast(info, ctypes.POINTER(ctypes.c_uint32 * 13)).contents  # VS_FIXEDFILEINFO
    ms, ls = words[2], words[3]
    return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"


class IDMAdapter(Adapter):
    name = "idm"
    display_name = "Internet Download Manager"
    automation = "cli"
    process_names = ["IDMan.exe", "IEMonitor.exe"]

    def __init__(self, options: dict | None = None) -> None:
        super().__init__(options)
        self.exe = Path(self.options.get("idman") or DEFAULT_IDMAN)
        self._job_urls: set[str] = set()
        self._windows_seen: dict[str, None] = {}
        self._launched = False  # only an IDM this adapter started is ever stopped by it
        self._last_look = 0.0

    # -- identity ------------------------------------------------------------------
    def check(self) -> None:
        if not self.exe.is_file():
            raise Unavailable(f"IDMan.exe not found at {self.exe}; pass --opt idm.idman=<path>")
        if not isolation.settings().get("desktop"):
            raise Unavailable("IDM can show windows while downloading; run with --desktop NAME to keep them off-screen")
        outside = self._running()
        if outside:
            raise Unavailable(f"IDM is already running outside the harness (pids {outside}): exit it from the "
                              "tray so the harness can apply settings and keep its windows off-screen")
        recovered = idm_registry.restore()
        if recovered:
            print(f"[idm] restored operator state left by a crashed run: {recovered}", flush=True)
        try:
            self._launch_idm()  # probe start: finds a registration prompt before any scenario runs
        finally:
            self._stop_idm()

    def version(self) -> str | None:
        return self.options.get("version") or file_version(self.exe)  # e.g. 6.43.19.2 = 6.43 Build 19

    def unsupported_reason(self, job: Job) -> str | None:
        if job.kind == "hls":
            return "IDM captures HLS through its browser integration; a bare .m3u8 via /d is untested -- run manually"
        return None

    def applied_settings(self, job: Job) -> dict:
        values = idm_registry.desired(job.policy, job.connections)
        temp = idm_registry.temp_path()
        return {"registry_HKCU_Software_DownloadManager": values, "verified": idm_registry.VERIFIED,
                "connections_per_file": values["MaxConnectionsNumber"] or idm_registry.DEFAULT_CONNECTIONS,
                "queue_concurrency": idm_registry.slots(job.policy, job.max_concurrent),
                "submission": "IDMan.exe /n /a /d URL /p DIR /f NAME per file, then /s",
                "temp_path": str(temp), "temp_same_volume": temp.drive.lower() == job.dest.drive.lower(),
                "confirmed_by": "adapter"}

    # -- driving -------------------------------------------------------------------
    def prepare(self, job: Job) -> None:
        self._require_stopped()
        self._job_urls = {spec.url for spec in job.files}
        stale = idm_registry.remove_entries(self._job_urls)
        if stale:
            print(f"[idm] removed stale list entries {stale}", flush=True)
        idm_registry.apply(idm_registry.desired(job.policy, job.connections),
                           idm_registry.slots(job.policy, job.max_concurrent))
        self._launch_idm()

    def start(self, job: Job) -> None:
        for spec in job.files:  # queue everything, then start the main queue once
            self._cli("/n", "/a", "/d", spec.url, "/p", str(job.dest), "/f", spec.name)
        self._cli("/s")

    def poll(self) -> dict | None:
        if time.time() - self._last_look < 1.0:
            return None  # looking costs IDM message-loop time: once a second is enough
        self._last_look = time.time()
        pids = self._running()
        found = idm_dialogs.dialogs(pids)
        self._windows_seen.update(dict.fromkeys(item["title"] or item["class"] for item in found))
        on_screen = idm_dialogs.operator_titles(pids) if found else []
        if on_screen:
            return {"failed": f"IDM window on the operator's desktop: {on_screen}"}
        reason = idm_dialogs.blocker(found)
        return {"failed": reason} if reason else None

    def relaunch(self, job: Job) -> None:
        self._launch_idm()
        self._cli("/s")  # unfinished entries are still in the main queue (added with /a)

    def cleanup(self) -> None:
        self._stop_idm()
        self._require_stopped()
        removed = idm_registry.remove_entries(self._job_urls)
        restored = idm_registry.restore()
        print(f"[idm] windows on the hidden desktop: {list(self._windows_seen) or 'none'}; removed "
              f"{len(removed)} list entries; restored {restored}", flush=True)
        self._windows_seen = {}

    # -- helpers -------------------------------------------------------------------
    def _running(self) -> list[int]:
        return [p.pid for p in psutil.process_iter(["name"]) if (p.info.get("name") or "").lower() == "idman.exe"]

    def _require_stopped(self) -> None:
        pids = self._running()
        if pids:
            raise RuntimeError(f"IDM is running (pids {pids}); its state can only be changed while it is stopped")

    def _cli(self, *args: str) -> None:
        # IDMan.exe hands the request to the running IDM instance and returns.
        isolation.run([str(self.exe), *args], timeout=60, check=True,
                      stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _launch_idm(self) -> None:
        proc = isolation.launch([str(self.exe), "/onboot"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._launched = True
        deadline = time.time() + 30
        while time.time() < deadline:
            pids = self._running()
            reason = idm_dialogs.blocker(idm_dialogs.dialogs(pids))
            if reason:
                idm_dialogs.decline(pids)
                raise Unavailable(reason)
            if idm_dialogs.main_window(pids):
                self._pids = pids
                return
            if proc.poll() is not None and not pids:
                raise Unavailable(f"IDM exited with code {proc.returncode} right after launch")
            time.sleep(0.1)  # waiting for IDM's main window, bounded by the deadline
        raise RuntimeError("IDM's main window did not appear within 30 s of launch")

    def _stop_idm(self) -> None:
        """Exit through IDM's own menu so it saves its list; kill only if it does not go."""
        self._pids = []
        if not self._launched:
            return
        self._launched = False
        procs = []
        for pid in self._running():
            try:
                procs.append(psutil.Process(pid))
            except psutil.NoSuchProcess:
                continue  # exited while listing: nothing to stop
        asked = idm_dialogs.request_exit([p.pid for p in procs])
        _gone, alive = psutil.wait_procs(procs, timeout=10 if asked else 0.5)
        for proc in alive:
            print(f"[idm] pid {proc.pid} did not exit (exit requested: {asked}); killing it", flush=True)
            try:
                proc.kill()
            except psutil.NoSuchProcess:
                continue  # exited between the wait and the kill
        psutil.wait_procs(alive, timeout=10)

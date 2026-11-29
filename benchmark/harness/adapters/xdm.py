"""Xtreme Download Manager 9 adapter via its headless command line.

XDM 9 (github.com/subhra74/xdm, GPL-3.0, Kotlin/Java on a bundled JVM) ships a
headless mode in the same ``xdm-app.exe`` as the GUI
(xdm-app/src/main/java/xdm/app/headless/CliOptions.kt):
  xdm-app --headless -o <folder> [-f <name>] [-s <segments>] [-y] [--quiet] <url>...
-f works with one URL only, and several URLs run one after another, so the
adapter starts one headless process per file and keeps ``max_concurrent`` of
them running (the GUI default is 3 parallel downloads, ``maxParallelDownloads``
in AppConfig.kt). -s defaults to 8, the same as the GUI's ``maxSegments``.
Headless runs alongside a running GUI instance and uses the same xdm-core
HTTP engine; it does not use the GUI queue or its settings file.

Why not the GUI: its only local surface is the browser-extension server on
127.0.0.1:8597 (xdm/integration/BrowserIntegration.kt, POST /download with the
extension's JSON), which cannot pick a folder or file name and opens the new
download dialog unless "Start downloads immediately" is on.

Files: the download is written in place to ``.<hex-id>.xdm-part`` in the target
folder and renamed to the final name on success (Models.kt ``partFileName``),
so the final name at full size means done. Exit code 0 = saved.

Resume: a killed headless process leaves its part file behind but a new
process gets a new id and starts over, so ``resume`` scenarios are unsupported.

TODO(user), once:
  1. ``winget install --id subhra74.XtremeDownloadManager -e``.
  2. Quit the GUI (tray -> Exit) before timed runs: the sampler attaches to
     every ``xdm-app.exe``, so a resident GUI would be counted too.
  3. Confirm with ``--opt xdm.confirmed=1``; ``--opt xdm.exe=<path>`` if not
     installed under C:\\Program Files\\XDM.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from .. import isolation
from .base import Adapter, Job, JobFile, Unavailable

DEFAULT_EXE = Path(r"C:\Program Files\XDM\xdm-app.exe")
DEFAULT_SEGMENTS = 8      # CliOptions.kt help text, AppConfig.maxSegments
DEFAULT_PARALLEL = 3      # AppConfig.maxParallelDownloads


class XDMAdapter(Adapter):
    name = "xdm"
    display_name = "Xtreme Download Manager"
    automation = "cli"
    process_names = ["xdm-app.exe"]

    def __init__(self, options: dict | None = None) -> None:
        super().__init__(options)
        self.exe = Path(self.options.get("exe") or DEFAULT_EXE)
        self._queue: list[JobFile] = []
        self._running: list[tuple[JobFile, subprocess.Popen]] = []
        self._failed: str | None = None
        self._job: Job | None = None

    def check(self) -> None:
        if not self.exe.is_file():
            raise Unavailable(f"xdm-app.exe not found at {self.exe}; pass --opt xdm.exe=<path>")

    def version(self) -> str | None:
        return self.options.get("version", "TODO: record XDM version from Help -> About")

    def unsupported_reason(self, job: Job) -> str | None:
        if job.kind == "resume":
            return "XDM headless restarts a killed download from zero (new id per process); GUI resume is manual"
        if job.kind == "hls":
            return "XDM remuxes HLS to MP4, so synthetic segments cannot match SHA-256; use --static-dir with real HLS"
        return None

    def _segments(self, job: Job) -> int:
        return job.connections if job.policy == "equalized" and job.connections else DEFAULT_SEGMENTS

    def _parallel(self, job: Job) -> int:
        return job.max_concurrent if job.policy == "equalized" and job.max_concurrent else DEFAULT_PARALLEL

    def applied_settings(self, job: Job) -> dict:
        return {"segments": self._segments(job), "parallel_processes": self._parallel(job),
                "confirmed_by": "adapter (headless CLI flags)"}

    def _launch(self, job: Job, spec: JobFile) -> None:
        log = open(job.dest.parent / f"xdm-{spec.name}.log", "wb")  # outside dest: not an unexpected file
        args = [str(self.exe), "--headless", "--quiet", "-y", "-o", str(job.dest), "-f", spec.name,
                "-s", str(self._segments(job)), spec.url]
        proc = isolation.launch(args, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        log.close()  # the child holds its own handle
        self._running.append((spec, proc))
        self._pids.append(proc.pid)

    def _top_up(self) -> None:
        job = self._job
        still = []
        for spec, proc in self._running:
            code = proc.poll()
            if code is None:
                still.append((spec, proc))
            elif code != 0 and not self._failed:
                self._failed = f"xdm-app --headless exited {code} for {spec.name} (see xdm-{spec.name}.log)"
        self._running = still
        self._pids = [proc.pid for _, proc in self._running]
        while job and self._queue and len(self._running) < self._parallel(job):
            self._launch(job, self._queue.pop(0))

    def start(self, job: Job) -> None:
        job.dest.mkdir(parents=True, exist_ok=True)
        self._job, self._failed = job, None
        self._queue, self._running, self._pids = list(job.files), [], []
        self._top_up()

    def poll(self) -> dict | None:
        self._top_up()
        if self._failed:
            return {"failed": self._failed}
        return {"done": not self._queue and not self._running}

    def cleanup(self) -> None:
        for _, proc in self._running:
            proc.kill()
        self._queue, self._running, self._pids, self._job = [], [], [], None

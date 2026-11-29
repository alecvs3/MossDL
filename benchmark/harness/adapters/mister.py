"""Mister Download Manager (MDM) adapter via its local automation API.

MDM 0.5.2 (GPL-3.0, own Rust engine; https://misterdownloadmanager.com/help/command-line.html):
  * The running app listens on 127.0.0.1:<port> and writes {"port", "token", "pid"}
    to %APPDATA%\\misterdownloadmanager\\ipc.json (token changes every start).
  * Protocol: one line of JSON with the token in, one line back.
      {"url", "dir", "name", "silent": true[, "later": true]}  -> ok
      {"query": "list"}            -> {"downloads": [{id, url, path, status, ...}], "queues": [...]}
      {"action": "remove", "ids": [..]}  -> {"done": [...], "skipped": [...]}
      {"action": "start_queue", "queue": "Main download queue"}
  * The API is off by default: ``misterdownloadmanager-cli api on`` once.
  * In flight a file is ``<name>.mdm.part`` with ``<name>.mdm.json`` resume state.

Submission: one file is added with ``silent`` and starts at once. Several files
are added with ``later`` and the main queue is started, so the queue's
"files at the same time" (default 4) is the concurrency in force.

Python launched through the Microsoft Store / Python Manager alias in
WindowsApps runs in an MSIX container that hides %APPDATA% entries created
outside it; run the harness with a plain python.exe or pass ``--opt ipc=<path>``.

TODO(user), once:
  1. Start MDM and run ``misterdownloadmanager-cli api on``.
  2. Options -> Connection -> "Default max. conn. number" (default 8; equalized: 8).
  3. Scheduler -> Main download queue -> "Download N files at the same time"
     (default 4; equalized: the scenario's max_concurrent).
  4. Untick "show download complete" dialog; then pass ``--opt mister.confirmed=1``.
"""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path

from ..lifecycle import ManagedApp
from .base import Adapter, Job, Unavailable

DATA_DIR = Path(os.environ.get("APPDATA", "")) / "misterdownloadmanager"
MAIN_QUEUE = "Main download queue"


class MisterAdapter(ManagedApp, Adapter):
    name = "mister"
    display_name = "Mister Download Manager"
    automation = "api"
    process_names = ["misterdownloadmanager.exe"]
    app_candidates = [r"%LOCALAPPDATA%\Programs\Mister Download Manager\misterdownloadmanager.exe"]
    app_args = ["/startup"]  # what its autostart entry uses

    def __init__(self, options: dict | None = None) -> None:
        super().__init__(options)
        self.ipc_path = Path(self.options.get("ipc") or DATA_DIR / "ipc.json")
        self._urls: set[str] = set()

    # -- transport -----------------------------------------------------------
    def _ipc(self) -> dict:
        try:
            return json.loads(self.ipc_path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise Unavailable(f"MDM is not running or {self.ipc_path} is hidden from this Python "
                              "(WindowsApps alias? use python.exe or --opt mister.ipc=<path>)") from exc

    def _call(self, body: dict):
        ipc = self._ipc()
        with socket.create_connection(("127.0.0.1", int(ipc["port"])), timeout=10) as sock:
            sock.sendall((json.dumps({"token": ipc["token"], **body}) + "\n").encode())
            line = sock.makefile("r", encoding="utf-8").readline().strip()
        if line == "ok":
            return line
        if line in ("denied", "busy", ""):
            raise RuntimeError(f"MDM API answered {line or 'nothing'!r} to {list(body)}")
        reply = json.loads(line)
        if isinstance(reply, dict) and "error" in reply:
            raise RuntimeError(f"MDM API error: {reply}")
        return reply

    def _ours(self) -> list[dict]:
        return [d for d in self._call({"query": "list"})["downloads"] if d.get("url") in self._urls]

    # -- identity / capability ---------------------------------------------
    def check(self) -> None:
        try:
            self._call({"query": "list"})
        except (OSError, RuntimeError, ValueError) as exc:
            raise Unavailable(f"MDM automation API not usable ({exc}); run `misterdownloadmanager-cli api on`") from exc
        self._require_no_completion_dialog()

    def _require_no_completion_dialog(self) -> None:
        # One "Download complete" window per file stays open and slows later trials
        # (final-isolated-20261128: many-100x10m rose 5.9 -> 16.1 s over four rounds).
        path = self.ipc_path.with_name("downloads.json")
        try:
            settings = json.loads(path.read_text(encoding="utf-8")).get("settings", {})
        except (OSError, ValueError) as exc:
            raise Unavailable(f"MDM settings unreadable at {path}: {exc}") from exc
        if settings.get("show_complete", True):
            raise Unavailable("MDM opens a completion window per file; untick its 'show download complete' dialog")

    def version(self) -> str | None:
        return self.options.get("version", "0.5.2")

    def unsupported_reason(self, job: Job) -> str | None:
        if job.kind == "hls":
            return "MDM hands HLS to yt-dlp (video-get); not comparable as a pasted .m3u8"
        return None

    def applied_settings(self, job: Job) -> dict:
        equalized = job.policy == "equalized"
        return {"max_connections": job.connections if equalized else 8,
                "files_at_once": (job.max_concurrent if equalized else 4) if len(job.files) > 1 else 1,
                "submission": "silent" if len(job.files) == 1 else "queue",
                "confirmed_by": "--opt confirmed (not verified)" if self.options.get("confirmed") else "UNCONFIRMED"}

    # -- driving -------------------------------------------------------------
    def prepare(self, job: Job) -> None:
        self._pids = [int(self._ipc()["pid"])]

    def start(self, job: Job) -> None:
        queued = len(job.files) > 1
        for spec in job.files:
            self._urls.add(spec.url)
            self._call({"url": spec.url, "dir": str(job.dest), "name": spec.name,
                        "silent": True, **({"later": True, "queue": MAIN_QUEUE} if queued else {})})
        if queued:
            self._call({"action": "start_queue", "queue": MAIN_QUEUE})

    def poll(self) -> dict | None:
        items = self._ours()
        failed = [f"{d.get('file')}: {d.get('error')}" for d in items if d.get("status") == "Error"]
        if failed:
            return {"failed": "; ".join(failed)[:300]}
        if items and len(items) >= len(self._urls) and all(d.get("status") == "Complete" for d in items):
            return {"done": True}
        return None

    def relaunch(self, job: Job) -> None:
        if getattr(self, "_app_proc", None) is not None:  # harness-managed: start it again itself
            self._app_proc = None
            self.ensure_running()
        print("[mister] Relaunch MDM; unfinished downloads resume from their .mdm.json state.", flush=True)

    def cleanup(self) -> None:
        items = self._ours()
        ids = [d["id"] for d in items]
        running = [d["id"] for d in items if d.get("status") != "Complete"]
        if running:  # MDM removes only stopped or finished downloads
            self._call({"action": "pause", "ids": running})
        if ids:
            reply = self._call({"action": "remove", "ids": ids})
            if reply.get("skipped"):
                print(f"[mister] not removed from the list: {reply['skipped']}", flush=True)
        self._urls.clear()

"""AB Download Manager adapter via its local integration REST API.

From REST-API.yml in the project repository (see RESEARCH.md):
  GET  http://localhost:15151/queues                 -> [{id, name}]
  POST http://localhost:15151/start-headless-download
       {downloadSource: {link, headers, downloadPage}, folder, name, queueId,
        startDownload, startQueue}
  POST http://localhost:15151/add                    -> opens the add dialog
The port is configurable in the app (default 15151). v1.10.3 restricted the
integration server to local connections.

startDownload/startQueue are not in REST-API.yml; they were read from the
installed 1.10.2 server jar (``NewDownloadTask``) and verified by probe
(2026-11-27). Without either flag the item is only *added* (status "Added")
and never starts, so every trial times out.

Submission modes:
  default           startDownload=true, no queue: each item starts at once,
                    like the browser extension's "Download" button.
  --opt queue_id=N  add to queue N with startQueue=true, so the queue's
                    "max concurrent" setting governs. Use a dedicated, empty
                    benchmark queue: starting a queue also starts any stale
                    items already in it.

List hygiene (root cause of repeat-trial timeouts, verified on 1.11.4): the app
keeps every finished item in its list (~/.abdm/config/download_db/downloadlist,
one JSON per item) and dedupes new items by folder + name against that list,
not against the disk (``OnDuplicateStrategy.AddNumbered``). A re-run into the
same trial folder therefore writes ``name_1.bin`` while the harness waits for
``name.bin``. The REST API has no remove endpoint (routes: /ping, /queues, /add,
/start-headless-download), so ``prepare`` and ``cleanup`` read the item ids
whose folder is this trial's folder from that directory and remove them with
the bundled ``ABDownloadManagerCli download remove <id>...`` (the app's own
interface; files are left to the harness).

Completion is read from disk. Thread count (default 8 on 1.10.2,
``threadCount`` in ~/.abdm/config/appSettings.json) is a global setting.
"""

from __future__ import annotations

import json
import os
import subprocess
import urllib.request
from pathlib import Path

from ..lifecycle import ManagedApp
from .base import Adapter, Job, Unavailable


def _settings_api_key() -> str | None:
    path = Path.home() / ".abdm" / "config" / "appSettings.json"
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("apiAuthKey") or None
    except (OSError, ValueError) as exc:
        print(f"[abdm] no API key from {path} ({type(exc).__name__}); pass --opt abdm.api_key=", flush=True)
        return None


DOWNLOAD_LIST = Path.home() / ".abdm" / "config" / "download_db" / "downloadlist"


def _same_folder(a: str, b: Path) -> bool:
    return os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(str(b)))


def list_ids_in_folder(folder: Path) -> list[int]:
    """Ids of AB DM list items saving into ``folder``; unreadable entries are reported, not skipped."""
    ids = []
    for entry in DOWNLOAD_LIST.glob("*.json"):
        try:
            item = json.loads(entry.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise RuntimeError(f"unreadable AB DM list entry {entry.name}: {type(exc).__name__}: {exc}") from exc
        if _same_folder(item.get("folder") or "", folder):
            ids.append(int(item["id"]))
    return sorted(ids)


class ABDMAdapter(ManagedApp, Adapter):
    name = "abdm"
    display_name = "AB Download Manager"
    automation = "api"
    process_names = ["ABDownloadManager.exe"]  # verified on 1.10.2 (two processes, one image name)
    app_candidates = [r"%LOCALAPPDATA%\ABDownloadManager\ABDownloadManager.exe"]
    app_args = ["--background"]  # what its autostart entry uses: tray only, no main window

    def __init__(self, options: dict | None = None) -> None:
        super().__init__(options)
        self.base = self.options.get("api", "http://127.0.0.1:15151")
        self.api_key = self.options.get("api_key") or _settings_api_key()

    def _request(self, path: str, body: dict | None = None):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            # 1.11.x answers 401 on POSTs without it, even with apiAuthEnabled=false.
            headers["X-API-Key"] = self.api_key
        request = urllib.request.Request(self.base + path, data=data, headers=headers,
                                         method="POST" if data is not None else "GET")
        with urllib.request.urlopen(request, timeout=10) as response:
            raw = response.read()
        try:
            return json.loads(raw)
        except ValueError:
            return raw.decode("utf-8", "replace")

    def check(self) -> None:
        try:
            self._request("/queues")
        except Exception as exc:
            raise Unavailable(f"AB Download Manager API not reachable at {self.base} ({exc})") from exc

    def version(self) -> str | None:
        if self.options.get("version"):
            return self.options["version"]
        marker = Path.home() / ".abdm" / "system" / ".version"  # written by the app on start
        try:
            return marker.read_text(encoding="utf-8").strip() or None
        except OSError:
            return None

    def unsupported_reason(self, job: Job) -> str | None:
        if job.kind == "hls":
            return "ABDM handles HLS only when captured by its browser extension, not as a pasted .m3u8 (issue #1138)"
        return None

    def applied_settings(self, job: Job) -> dict:
        return {"thread_count": job.connections if job.policy == "equalized" else "default",
                "max_concurrent": job.max_concurrent if job.policy == "equalized" else "default",
                "submission": (f"queue {self.options['queue_id']} + startQueue"
                               if self.options.get("queue_id") is not None else "startDownload (no queue)"),
                "confirmed_by": "--opt confirmed (not verified)" if self.options.get("confirmed") else "UNCONFIRMED"}

    def cli_path(self) -> Path:
        argv = self.app_argv()
        if argv is None:
            raise Unavailable("AB Download Manager executable not found; pass --opt abdm.exe=")
        return Path(argv[0]).with_name("ABDownloadManagerCli.exe")

    def remove_list_items(self, folder: Path) -> int:
        """Remove AB DM's list items for ``folder`` (not the files); returns how many."""
        ids = list_ids_in_folder(folder)
        if not ids:
            return 0
        self.check()  # the CLI would otherwise start a second, unisolated app to talk to
        result = subprocess.run([str(self.cli_path()), "download", "remove", *map(str, ids)],
                                capture_output=True, text=True, timeout=120,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        left = list_ids_in_folder(folder)
        if result.returncode != 0 or left:
            raise RuntimeError(f"ABDownloadManagerCli remove exited {result.returncode}, {len(left)} item(s) left: "
                               f"{(result.stderr or result.stdout).strip()[:300]}")
        return len(ids)

    def prepare(self, job: Job) -> None:
        self._folder = job.dest
        stale = self.remove_list_items(job.dest)  # left by an earlier run with the same run id
        if stale:
            print(f"[abdm] removed {stale} stale list item(s) for {job.dest}", flush=True)

    def start(self, job: Job) -> None:
        queue_id = self.options.get("queue_id")
        for spec in job.files:
            task = {"downloadSource": {"link": spec.url, "headers": {}, "downloadPage": None},
                    "folder": str(job.dest), "name": spec.name}
            if queue_id is not None:
                task.update(queueId=int(queue_id), startQueue=True)
            else:
                task["startDownload"] = True
            reply = self._request("/start-headless-download", task)
            if isinstance(reply, str) and reply.strip().upper() not in ("OK", ""):
                raise RuntimeError(f"ABDM refused {spec.name}: {reply[:200]}")

    def on_app_started(self) -> None:
        self.api_key = self.options.get("api_key") or _settings_api_key()  # written on first start

    def relaunch(self, job: Job) -> None:
        if getattr(self, "_app_proc", None) is not None:  # harness-managed: start it again itself
            self._app_proc = None
            self.ensure_running()
        print("[abdm] Relaunch AB Download Manager and resume the unfinished download.", flush=True)

    def cleanup(self) -> None:
        folder = getattr(self, "_folder", None)
        if folder is not None:
            self.remove_list_items(folder)  # raises; the runner records it in the trial's notes
            self._folder = None

"""Motrix adapter via the bundled aria2 JSON-RPC interface.

Facts this relies on (see RESEARCH.md for sources):
  * Motrix 1.x starts a bundled aria2c with RPC on port 16800 (ENGINE_RPC_PORT)
    and, by default, split = max-connection-per-server = 64 (a patched aria2;
    upstream caps max-connection-per-server at 16) and min-split-size=1M.
  * The RPC port/secret (Preferences > Advanced; secret empty by default) are
    read from the running engine's command line, else %APPDATA%/Motrix/system.json;
    ``--opt motrix.port=`` / ``--opt motrix.secret=`` override.
  * Motrix 2 (beta, "Motrix Turbo") still bundles an aria2 fork but fronts it
    with MDXP (JSON-RPC 2.0, port 16801 in Docker). Whether raw aria2 RPC stays
    reachable in v2 is UNVERIFIED -- use Motrix 1.8.x stable for this adapter,
    or verify and set ``--opt port=...``.

The same adapter drives a plain ``aria2c --enable-rpc`` as a neutral reference
(``--client aria2``); install aria2 yourself, the harness never downloads it.

Operator: start Motrix before the run; disable "notify on completion"; the
download folder need not be set (the adapter passes ``dir`` per task).
"""

from __future__ import annotations

import json
import os
import shutil
import time
import urllib.request
import uuid
from pathlib import Path

import psutil

from ..lifecycle import ManagedApp
from .base import Adapter, Job, Unavailable


class Aria2RpcAdapter(ManagedApp, Adapter):
    name = "aria2"
    display_name = "aria2 (reference)"
    automation = "api"
    # Matched by pid, not image name: the sampler and kill() would otherwise
    # also catch the aria2c that Motrix bundles.
    process_names: list[str] = []
    default_port = 6800

    def __init__(self, options: dict | None = None) -> None:
        super().__init__(options)
        self.port = int(self.options.get("port", self.default_port))
        self.url = f"http://127.0.0.1:{self.port}/jsonrpc"
        self.secret = self.options.get("secret", "")
        self.gids: dict[str, str] = {}

    def app_argv(self) -> list[str] | None:
        """--manage-apps: a private aria2c on this adapter's port (``--opt aria2.exe=`` or PATH)."""
        exe = self.options.get("exe") or shutil.which("aria2c")
        if not exe:
            return None
        return [exe, "--enable-rpc", f"--rpc-listen-port={self.port}", "--quiet",
                *([f"--rpc-secret={self.secret}"] if self.secret else [])]

    def pids(self) -> list[int]:
        # Stand-alone aria2c on *this* RPC port only: Motrix's bundled engine belongs to
        # the motrix client, and another aria2c (another run) must not be sampled or killed.
        found = []
        for proc in psutil.process_iter(["name", "exe"]):
            if (proc.info.get("name") or "").lower() != "aria2c.exe" or _is_motrix_engine(proc.info.get("exe")):
                continue
            try:
                port = int(_engine_flags(proc).get("rpc-listen-port", 6800))
            except (psutil.Error, ValueError) as exc:
                print(f"[aria2] pid {proc.pid} not attributable to port {self.port}: {exc}", flush=True)
                continue
            if port == self.port:
                found.append(proc.pid)
        return found

    def kill(self) -> None:
        self._pids = self.pids()
        super().kill()

    def _call(self, method: str, *params):
        args = ([f"token:{self.secret}"] if self.secret else []) + list(params)
        body = json.dumps({"jsonrpc": "2.0", "id": uuid.uuid4().hex, "method": method, "params": args}).encode()
        request = urllib.request.Request(self.url, data=body, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=10) as response:
            reply = json.loads(response.read())
        if "error" in reply:
            raise RuntimeError(f"aria2 {method}: {reply['error']}")
        return reply["result"]

    def version(self) -> str | None:
        try:
            return "aria2 " + self._call("aria2.getVersion")["version"]
        except Exception as exc:  # reported, not hidden: version is part of the record
            return f"unknown ({type(exc).__name__})"

    def check(self) -> None:
        try:
            self._call("aria2.getVersion")
        except Exception as exc:
            raise Unavailable(f"{self.display_name}: RPC not reachable at {self.url} ({exc})") from exc

    def unsupported_reason(self, job: Job) -> str | None:
        if job.kind == "hls":
            return "aria2 has no HLS playlist support"
        return None

    def applied_settings(self, job: Job) -> dict:
        if job.policy == "equalized":
            return {"split": job.connections, "max-connection-per-server": job.connections,
                    "max-concurrent-downloads": job.max_concurrent, "confirmed_by": "adapter"}
        return {"note": "client defaults (Motrix 1.x: split=64, max-connection-per-server=64, min-split-size=1M)",
                "confirmed_by": "defaults"}

    def start(self, job: Job) -> None:
        self.gids = {}
        if job.policy == "equalized" and job.max_concurrent:
            self._call("aria2.changeGlobalOption", {"max-concurrent-downloads": str(job.max_concurrent)})
        for spec in job.files:
            options = {"dir": str(job.dest), "out": spec.name}
            if job.policy == "equalized" and job.connections:
                options.update({"split": str(job.connections), "max-connection-per-server": str(job.connections)})
            self.gids[self._call("aria2.addUri", [spec.url], options)] = spec.name

    def relaunch(self, job: Job) -> None:
        # aria2 resumes from its .aria2 control file when the same file is re-added.
        if getattr(self, "_app_proc", None) is not None:  # harness-managed: start it again itself
            self._app_proc = None
            self.ensure_running()
        deadline = time.time() + 60
        while True:
            try:
                self._call("aria2.getVersion")
                break
            except Exception:
                if time.time() > deadline:
                    raise Unavailable("relaunch the client manually; RPC did not come back within 60 s")
                time.sleep(1)
        self.start(job)

    def poll(self) -> dict | None:
        failed = []
        done = 0
        for gid, name in self.gids.items():
            status = self._call("aria2.tellStatus", gid, ["status", "errorMessage"])
            if status["status"] == "complete":
                done += 1
            elif status["status"] in ("error", "removed"):
                failed.append(f"{name}: {status.get('errorMessage')}")
        if failed:
            return {"failed": "; ".join(failed)[:800]}
        return {"done": done == len(self.gids)}

    def cleanup(self) -> None:
        for gid in self.gids:
            try:
                self._call("aria2.removeDownloadResult", gid)
            except Exception as exc:
                print(f"[aria2] removeDownloadResult failed for trial GID {gid}: {exc}")


def _engine_flags(proc: psutil.Process) -> dict:
    flags = {}
    for arg in proc.cmdline():
        if arg.startswith("--") and "=" in arg:
            key, _, value = arg[2:].partition("=")
            flags[key] = value
    return flags


def _is_motrix_engine(exe: str | None) -> bool:
    return "/motrix/resources/engine/" in (exe or "").replace("\\", "/").lower()


def motrix_processes() -> list[psutil.Process]:
    """Motrix.exe plus the aria2c it bundles (``resources/engine``), never a stand-alone aria2c."""
    found = []
    for proc in psutil.process_iter(["name", "exe"]):
        name = (proc.info.get("name") or "").lower()
        if name == "motrix.exe" or (name == "aria2c.exe" and _is_motrix_engine(proc.info.get("exe"))):
            found.append(proc)
    return found


def motrix_engine_settings() -> tuple[dict, str]:
    """RPC port/secret Motrix actually started its engine with.

    Motrix 1.x persists them as ``rpc-listen-port``/``rpc-secret`` in
    ``%APPDATA%/Motrix/system.json`` and passes them to the bundled aria2c on the
    command line (an empty secret is omitted). The command line is read first:
    it is what is in force, and the Python install manager's MSIX Python cannot
    see files other apps created under %APPDATA%.
    """
    for proc in motrix_processes():
        try:
            if proc.name().lower() == "aria2c.exe":
                return _engine_flags(proc), f"engine command line (pid {proc.pid})"
        except psutil.Error as exc:
            print(f"[motrix] engine pid {proc.pid} unreadable: {exc}", flush=True)
    path = Path(os.environ.get("APPDATA", "")) / "Motrix" / "system.json"
    try:
        return json.loads(path.read_text(encoding="utf-8")), str(path)
    except (OSError, ValueError) as exc:
        return {}, f"no Motrix engine running and {path} unreadable ({type(exc).__name__})"


class MotrixAdapter(Aria2RpcAdapter):
    name = "motrix"
    display_name = "Motrix"
    # Motrix.exe roots the tree; its engine is a child. A stand-alone reference
    # aria2c.exe must not be sampled or killed as part of Motrix.
    process_names = ["Motrix.exe"]
    default_port = 16800
    app_candidates = [r"%LOCALAPPDATA%\Programs\Motrix\Motrix.exe"]

    def __init__(self, options: dict | None = None) -> None:
        self._explicit = {key for key in ("port", "secret") if key in (options or {})}
        super().__init__(self._with_engine_settings(dict(options or {})))

    def _with_engine_settings(self, options: dict) -> dict:
        settings, source = motrix_engine_settings()
        # Explicit --opt wins; otherwise use what Motrix itself configured.
        if "port" not in self._explicit and settings.get("rpc-listen-port"):
            options["port"] = settings["rpc-listen-port"]
        if "secret" not in self._explicit and settings.get("rpc-secret"):
            options["secret"] = settings["rpc-secret"]
        print(f"[motrix] RPC settings from {source}: port={options.get('port', self.default_port)} "
              f"secret={'set' if options.get('secret') else 'empty'}", flush=True)
        return options

    def app_argv(self) -> list[str] | None:
        return ManagedApp.app_argv(self)  # the Motrix app, not a private aria2c

    def app_ready(self) -> str | None:
        if not any(p.name().lower() == "aria2c.exe" for p in motrix_processes()):
            return "Motrix engine (bundled aria2c) not started yet"
        self.on_app_started()  # the engine's command line now says which port/secret it uses
        return super().app_ready()

    def on_app_started(self) -> None:
        self.options = self._with_engine_settings(self.options)
        self.port = int(self.options.get("port", self.default_port))
        self.url = f"http://127.0.0.1:{self.port}/jsonrpc"
        self.secret = self.options.get("secret", "")

    def pids(self) -> list[int]:
        return [proc.pid for proc in motrix_processes()]

    def version(self) -> str | None:
        engine = super().version()
        app = self.options.get("version", "TODO: record Motrix version from About")
        return f"{app} / {engine}"

    def relaunch(self, job: Job) -> None:
        print("[motrix] Relaunch Motrix now (Start menu). Waiting for its aria2 RPC...", flush=True)
        super().relaunch(job)

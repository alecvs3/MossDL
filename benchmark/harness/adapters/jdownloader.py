"""JDownloader 2 adapter: a private copy of the install, driven by JD's local Deprecated API.

Why not Folder Watch / Click'n'Load: Folder Watch is an optional extension (absent in a
stock install), and Click'n'Load (127.0.0.1:9666) only drops links into the
LinkGrabber with no destination or autostart. The Deprecated API
(``RemoteAPIConfig.deprecatedapienabled``, http://127.0.0.1:3128, self-documented at
/help) is part of the core and needs no account:

  submit      /linkgrabberv2/addLinks {links, destinationFolder, packageName, autostart}
  policy      /config/set GeneralSettings MaxChunksPerFile / MaxSimultaneDownloads (live)
  status      /downloadsV2/queryLinks, /linkgrabberv2/queryLinks
  cleanup     /downloadsV2/removeLinks, /linkgrabberv2/clearList
  close       /system/exitJD

The copy (``jd_sandbox``) lives in ``--opt jdownloader.sandbox`` (default
%LOCALAPPDATA%/mossdl-bench/jdownloader2), so the operator's JD, its download list and
its settings are never modified. It is started with javaw (minimised to tray, silent
mode on, bubbles/updates/extraction off) through ``isolation.launch``; run with
``--desktop`` so its tray icon and any window stay on the hidden desktop (verified: no
visible window there during start-up or downloads). There is no usable headless mode.

Defaults policy = factory defaults (1 chunk per file, 3 simultaneous downloads,
per-host limit off). Completion is decided by the runner from the files (JD writes
``<name>.part`` and renames at the end); poll() only reports links JD gave up on.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import psutil

from .. import isolation
from .base import Adapter, Job, Unavailable
from .jd_sandbox import LINKGRABBER, Api, build, java_argv

FACTORY = {"MaxChunksPerFile": 1, "MaxSimultaneDownloads": 3}
MAX_STARTS = 4  # one self-update can take two installs (updater, then core): see _launch
FAILED_ICONS = {"false", "error"}  # statusIconKey of offline / plugin-defect / skipped links


class JDownloaderAdapter(Adapter):
    name = "jdownloader"
    display_name = "JDownloader 2"
    automation = "api"
    process_names = ["javaw.exe"]  # sampler; kill() only touches the sandbox's own JVM

    def __init__(self, options: dict | None = None) -> None:
        super().__init__(options)
        self.home = Path(self.options["jd_home"]) if self.options.get("jd_home") else None
        default_box = Path(os.environ.get("LOCALAPPDATA", ".")) / "mossdl-bench" / "jdownloader2"
        self.sandbox = Path(self.options.get("sandbox") or default_box)
        self.api = Api(self.options.get("api", "http://127.0.0.1:3128"))
        self._proc: subprocess.Popen | None = None
        self._policy: dict | None = None
        self._package = ""
        self._submitted_at = 0.0
        self._last_poll = (0.0, {})

    # -- identity ------------------------------------------------------------
    def check(self) -> None:
        if not self.home or not (self.home / "JDownloader.jar").is_file():
            raise Unavailable("JDownloader 2 not found: pass --opt jdownloader.jd_home=<install dir>")
        if not (self.home / "jre" / "bin" / "javaw.exe").is_file():
            raise Unavailable(f"bundled JRE missing in {self.home / 'jre'}; reinstall JD from jdownloader.org")

    def version(self) -> str | None:
        if self.options.get("version"):
            return self.options["version"]
        # The sandbox copy is what runs (it self-updates); fall back to the operator's install.
        source = self.sandbox if (self.sandbox / "build.json").is_file() else self.home
        try:  # written by JD's updater; JDownloaderRevision matches Help -> About
            build_info = json.loads((source / "build.json").read_text(encoding="utf-8")) if source else {}
        except (OSError, ValueError) as exc:
            print(f"[jdownloader] build.json unreadable: {exc}", flush=True)
            return None
        rev = build_info.get("JDownloaderRevision")
        return f"2.0 r{rev} ({build_info.get('buildDate', '?')})" if rev else None

    def applied_settings(self, job: Job) -> dict:
        return {**self._wanted(job), "per_host_limit": "off (factory)", "via": "deprecated API config/set",
                "sandbox": str(self.sandbox),
                "autoconfirm_delay_ms": 0, "confirmed_by": "adapter: config/set, read back in prepare()"}

    @staticmethod
    def _wanted(job: Job) -> dict:
        if job.policy != "equalized":
            return dict(FACTORY)
        return {"MaxChunksPerFile": job.connections or FACTORY["MaxChunksPerFile"],
                "MaxSimultaneDownloads": job.max_concurrent or FACTORY["MaxSimultaneDownloads"]}

    # -- lifecycle -------------------------------------------------------------
    def _alive(self) -> bool:
        try:
            return self.api("/jd/version", timeout=2) is not None
        except OSError:
            return False

    def _launch(self) -> None:
        if self._alive():
            raise Unavailable(f"something already answers on {self.api.base} (another JD with the Deprecated "
                              "API on?); close it, the benchmark runs its own copy")
        build(self.home, self.sandbox)
        # JD installs a downloaded update at start-up and then restarts itself. -norestart
        # makes it exit 0 instead, and we start it again here, so the new JVM is still
        # launched by isolation (hidden desktop, job, affinity) rather than by JD's restarter.
        for attempt in range(1, MAX_STARTS + 1):
            self._proc = isolation.launch(java_argv(self.sandbox), cwd=str(self.sandbox),
                                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                          stderr=subprocess.DEVNULL)
            self._pids = [self._proc.pid]
            code = self._wait_ready()
            if code is None:
                break
            if code != 0 or attempt == MAX_STARTS:
                raise Unavailable(f"JD exited with {code} during startup (start {attempt}/{MAX_STARTS}); "
                                  f"see {self.sandbox / 'logs'} and logs/updatehistory")
            print(f"[jdownloader] JD exited 0 during start {attempt} (installed an update, -norestart);"
                  " starting it again", flush=True)
        self._policy = None
        delay = self.api.get("AutoConfirmDelay", LINKGRABBER)
        if delay != 0:
            raise Unavailable(f"JD ignored autoconfirmdelay=0 (reports {delay}); trials would wait for it")
        print(f"[jdownloader] sandbox JD up (pid {self._proc.pid})", flush=True)

    def _wait_ready(self) -> int | None:
        """None once the API answers; the exit code if JD quits first."""
        deadline = time.time() + 180
        while not self._alive():
            if self._proc.poll() is not None:
                return self._proc.returncode
            if time.time() > deadline:
                raise Unavailable("JD API did not answer within 180 s of launch")
            time.sleep(1)  # bounded readiness poll of the API
        return None

    def prepare(self, job: Job) -> None:
        """Untimed: JD running, policy applied and read back, lists empty."""
        if self._proc is None or self._proc.poll() is not None:
            self._launch()
        wanted = self._wanted(job)
        if self._policy != wanted:
            for key, value in wanted.items():
                self.api.set(key, value)
            got = {key: self.api.get(key) for key in wanted}
            if got != wanted:
                raise RuntimeError(f"JD policy not applied: wanted {wanted}, JD reports {got}")
            self._policy = wanted
        self.cleanup()

    def start(self, job: Job) -> None:
        self._package = f"bench-{job.dest.parent.name}"
        self._submitted_at = time.time()
        self._last_poll = (0.0, {})
        self.api("/linkgrabberv2/addLinks", {
            "links": "\n".join(spec.url for spec in job.files), "destinationFolder": str(job.dest),
            "packageName": self._package, "autostart": True, "overwritePackagizerRules": True})

    def poll(self) -> dict | None:
        """{} while fine (completion comes from the files); {"failed": ...} for links JD gave up on."""
        if time.time() - self._last_poll[0] < 1.0:  # keep API chatter to 1/s, not the runner's 10/s
            return self._last_poll[1]
        result: dict = {}
        links = self.api("/downloadsV2/queryLinks", {"status": True, "finished": True, "skipped": True}) or []
        bad = [f"{l.get('name')}: {l.get('status')}" for l in links
               if l.get("skipped") or (not l.get("finished") and l.get("statusIconKey") in FAILED_ICONS)]
        stuck = self.api("/linkgrabberv2/queryLinks", {"availability": True}) or []
        if any(l.get("availability") == "OFFLINE" for l in stuck):
            bad += [f"{l.get('name')}: offline in LinkGrabber" for l in stuck]
        elif stuck and time.time() - self._submitted_at > 30:
            bad += [f"{len(stuck)} link(s) still in LinkGrabber 30 s after submit (autostart ignored)"]
        if bad:
            result = {"failed": "; ".join(bad)[:800]}
        self._last_poll = (time.time(), result)
        return result

    def cleanup(self) -> None:
        """Empty both lists of the sandbox (it holds only benchmark links); files stay on disk."""
        self.api("/downloadcontroller/stop")
        links = self.api("/downloadsV2/queryLinks", {}) or []
        packages = self.api("/downloadsV2/queryPackages", {}) or []
        if links or packages:
            self.api("/downloadsV2/removeLinks", [l["uuid"] for l in links], [p["uuid"] for p in packages])
        self.api("/linkgrabberv2/clearList")
        left = self.api("/downloadsV2/queryLinks", {}) or []
        if left:
            raise RuntimeError(f"JD kept {len(left)} link(s) after removeLinks")

    # -- resume scenario ---------------------------------------------------------
    def _sandbox_jvms(self) -> list[psutil.Process]:
        found = []
        for proc in psutil.process_iter(["name", "cwd"]):
            if (proc.info.get("name") or "").lower() == "javaw.exe" and proc.info.get("cwd") \
                    and Path(proc.info["cwd"]).resolve() == self.sandbox.resolve():
                found.append(proc)
        return found

    def kill(self) -> None:
        victims = self._sandbox_jvms()
        own = self._proc
        if own is not None and own.poll() is None and own.pid not in {p.pid for p in victims}:
            victims.append(psutil.Process(own.pid))  # cwd unreadable: fall back to our own pid
        for proc in victims:
            proc.kill()
        psutil.wait_procs(victims, timeout=10)
        self._proc = None

    def relaunch(self, job: Job) -> None:
        """Restart the sandbox JD; resume from its saved list, or re-add (JD continues the .part)."""
        self._launch()
        for key, value in self._wanted(job).items():
            self.api.set(key, value)
        self._policy = self._wanted(job)
        if self.api("/downloadsV2/queryLinks", {}):
            self.api("/downloadcontroller/start")
        else:
            print("[jdownloader] list not saved before the kill; re-adding the links", flush=True)
            self.start(job)

    def shutdown(self) -> None:
        """Close the sandbox JD at the end of the run (the operator's own JD is never touched)."""
        if self._proc is None:
            return
        try:
            self.api("/system/exitJD", timeout=5)
        except OSError as exc:
            print(f"[jdownloader] exitJD failed ({exc}); killing the sandbox JVM", flush=True)
        try:
            self._proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            print("[jdownloader] JD still running 30 s after exitJD; killing it", flush=True)
            self.kill()
        self._proc = None

"""One off-screen window on the real engine, with a throwaway data folder."""

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path
from typing import Callable

from verify_gpui_ui import OUT_DIR, REPO_ROOT, GpuiDriverSession, build_driver_binary

from .server import Files, serve


def copy_of_app(skip_build: bool) -> Path:
    built = build_driver_binary(skip_build)
    # A copy, because another build may replace the file while this runs. It stays in the checkout, where it finds the engine.
    exe = built.parent.parent / "live-check" / f"{os.getpid()}-{built.name}"
    exe.parent.mkdir(exist_ok=True)
    shutil.copy2(built, exe)
    return exe


def prepare(folder: Path, base: str, onboarded: bool) -> None:
    """Settings the engine finds on its first start, so that it has no reason to look outside this computer."""
    sys.path.insert(0, str(REPO_ROOT))
    from engine.db import TaskStore

    store = TaskStore(folder / "downloads.sqlite3")
    store.set_setting("ui_settings", {
        "general": {"onboardingCompleted": onboarded, "tutorialCompleted": onboarded, "autoExtractArchives": False},
        "network": {"adblockFullLists": False},
        "captcha": {"captchaAutoSolveExplore": False},
    })
    store.set_setting("scheduler_default_moved", True)
    store.save_route_profile({"id": "direct", "kind": "direct", "enabled": True, "healthcheck_url": f"{base}/ip"})
    store.db.close()


class Live:
    def __init__(self, page: str, exe: Path, folder: Path, base: str, onboarded: bool = True) -> None:
        self.page, self.exe, self.folder, self.base = page, exe, folder, base
        self.guard_log = folder / "outside.log"
        self.clipboard = folder / "clipboard.txt"
        prepare(folder, base, onboarded)
        self.open()

    def open(self) -> None:
        os.environ["PYTHONPATH"] = str(Path(__file__).parent / "guard")
        os.environ["MOSSDL_LIVE_GUARD_LOG"] = str(self.guard_log)
        # The guard sees only Python's own sockets. curl and Rust follow these instead, and the server refuses.
        for name in ("http_proxy", "https_proxy", "all_proxy"):
            os.environ[name] = os.environ[name.upper()] = self.base
        os.environ["no_proxy"] = os.environ["NO_PROXY"] = "127.0.0.1,localhost,::1"
        # What this person copied is not the window's business; `copy` fills this file instead.
        os.environ["MOSSDL_DRIVER_CLIPBOARD"] = str(self.clipboard)
        # Secrets stay in the engine's memory instead of this user's Windows credentials.
        os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"
        if self.page in ("passwords", "dialogs"):  # Rust keeps the password and the engine reads it, as in the keychain of Windows.
            os.environ["PYTHON_KEYRING_BACKEND"] = "file_keyring.Keyring"
            os.environ["MOSSDL_TEST_KEYRING"] = str(self.folder / "keyring.json")
        self.ui = GpuiDriverSession(self.exe, data_dir=self.folder)
        self.send = self.ui.send

    def restart(self) -> None:
        self.ui.close()
        self.open()

    # The engine's side

    def rows(self, query: str, *args: object) -> list[dict]:
        database = (self.folder / "downloads.sqlite3").as_posix()
        with closing(sqlite3.connect(f"file:{database}?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(query, args)]

    def tasks(self) -> dict[str, dict]:
        return {row["source_url"].rsplit("/", 1)[-1]: row for row in self.rows("SELECT * FROM tasks")}

    def state(self, name: str, wanted: str) -> Callable:
        return lambda: (task := self.tasks().get(name)) and task["state"] == wanted and task

    def setting(self, key: str, default: object = None) -> object:
        found = self.rows("SELECT value_json FROM settings WHERE key=?", key)
        return json.loads(found[0]["value_json"]) if found else default

    # The window's side

    def find(self, selector: str) -> list[dict]:
        return self.send(f"find {selector}")["elements"]

    def shown(self, selector: str) -> bool:
        return len(self.find(selector)) > 0

    def label(self, id: str) -> str:
        found = self.find(f'id:"{id}"')
        return (found[0]["label"] or "") if found else ""

    def click(self, id: str, how: str = "") -> None:
        self.send(f'click id:"{id}" {how}'.strip())
        self.send("frame 2")

    def fill(self, id: str, text: str) -> None:
        self.click(id)
        self.send("key ctrl-a")
        self.send(f"type {json.dumps(text, ensure_ascii=False)}")
        self.send("frame 2")

    def copy(self, text: str) -> None:
        self.clipboard.write_text(text, encoding="utf-8")

    def go(self, page: str) -> None:
        self.click(f"nav-{page}")

    def shot(self, name: str) -> None:
        self.ui.screenshot(f"live_{self.page}_{name}.png")

    # Both

    def wait(self, what: str, ready: Callable, seconds: float = 20.0, settle: bool = False):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if result := ready():
                print(f"ok  {what}", flush=True)
                if settle:  # The window refreshes at least every 1.5 s; give it one refresh.
                    self.send("wait 1700")
                return result
            self.send("wait 100")
        states = {task["source_url"]: " ".join(filter(None, (task["state"], task["display_name"], task["error"]))) for task in self.tasks().values()}
        raise AssertionError(f"{what}: not within {seconds:.0f} s; tasks: {states}")

    def keep_archive(self) -> None:
        """A finished set asks whether to unpack it, as the checks turn unpacking off. The question covers everything else."""
        self.wait("it asks whether to extract", lambda: self.shown('id:"choice-keep"'), 30)
        self.click("choice-keep")
        self.wait("the question is gone", lambda: not self.shown('id:"choice-keep"'))

    def ready(self) -> None:
        self.wait("engine ready", lambda: self.shown('id:"nav-downloads"') and not self.shown('id:"setup-wizard"'))

    def checked(self) -> None:
        """Waits until the Add window has looked at its links."""
        started = time.monotonic()
        while self.label("add-url-submit") in ("Checking…", "Adding…"):
            assert time.monotonic() - started < 45, "checking a link takes more than 45 s"
            self.send("wait 100")

    def add(self, name: str) -> None:
        self.send("key ctrl-n")
        self.send("frame 2")
        self.send(f'type "{self.base}/{name}"')
        self.checked()
        # Not Enter: that opens a dead link's error page in Explore.
        self.click("add-url-submit")
        started = time.monotonic()
        while self.shown('id:"add-url-submit"'):
            assert time.monotonic() - started < 30, f"adding {name} takes more than 30 s"
            self.send("wait 100")
        print(f"ok  {name} accepted after {time.monotonic() - started:.1f} s", flush=True)


def remove_when_closed(exe: Path, seconds: float = 5.0) -> None:
    """Windows can hold on to a program for a moment after it ended."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            return exe.unlink(missing_ok=True)
        except PermissionError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.2)


def run(page: str, check: Callable[[Live], None], handler: type[Files] = Files, onboarded: bool = True) -> None:
    server = serve(handler)
    exe = copy_of_app("--no-build" in sys.argv)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix=f"mossdl-live-{page}-", ignore_cleanup_errors=True) as folder:
        live = Live(page, exe, Path(folder), f"http://127.0.0.1:{server.server_port}", onboarded)
        try:
            check(live)
        except BaseException:
            live.ui.screenshot(f"live_{page}_failure.png")
            print((Path(folder) / "ui-stderr.log").read_text(encoding="utf-8")[-3000:])
            raise
        finally:
            live.ui.close()
            server.shutdown()
            remove_when_closed(exe)
            asked = set(live.guard_log.read_text(encoding="utf-8").split()) if live.guard_log.exists() else set()
            if (asked := asked | handler.outside):
                print(f"refused, not this computer: {sorted(asked)}")
    print(f"{page} works on the real engine ({time.monotonic() - started:.0f} s).")

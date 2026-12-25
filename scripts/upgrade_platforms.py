"""How each system installs MossDL and how a test talks to its window."""
from __future__ import annotations

import json
import os
import plistlib
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

INVOKE = "window.__TAURI_INTERNALS__.invoke('engine_request', {method, params})"
READY = "return !!(window.__TAURI_INTERNALS__ && document.querySelector('#root') && document.querySelector('#root').childElementCount)"


def run(*command: object, ok: tuple[int, ...] = (0,), timeout: float = 300) -> str:
    done = subprocess.run([str(part) for part in command], capture_output=True, text=True, errors="replace", timeout=timeout)
    if done.returncode not in ok:
        raise RuntimeError(f"{command[0]} exited with {done.returncode}: {(done.stdout + done.stderr)[-1500:]}")
    return done.stdout


def one(folder: Path, pattern: str) -> Path:
    found = sorted(folder.glob(pattern))
    if len(found) != 1:
        raise RuntimeError(f"expected one {pattern} in {folder}, found {[p.name for p in found]}")
    return found[0]


def version_in(name: str) -> str:
    return re.search(r"\d+\.\d+\.\d+", name).group()


def poll(action, seconds: float, what: str):
    deadline, last = time.monotonic() + seconds, None
    while time.monotonic() < deadline:
        try:
            value = action()
            if value:
                return value
        except Exception as error:  # not started yet; reported below if it never is
            last = error
        time.sleep(0.2)
    raise RuntimeError(f"{what} within {seconds:.0f} s; last error: {last}")


# --- Windows: WebView2 speaks the Chrome DevTools protocol -------------------

DEBUG_PORT = 9222


def allow_debugging(exe_name: str) -> None:
    """Through the policy: the environment variables had no effect on GitHub's machines,
    where everything runs as administrator."""
    import winreg
    path = r"SOFTWARE\Policies\Microsoft\Edge\WebView2\AdditionalBrowserArguments"
    with winreg.CreateKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
        winreg.SetValueEx(key, exe_name, 0, winreg.REG_SZ, f"--remote-debugging-port={DEBUG_PORT}")


def describe_windows_desktop() -> None:
    if os.environ.get("CI") != "true":
        return  # it prints the logs of the installed MossDL
    script = """
    Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'MossDL|transfer-engine|msedgewebview2' } |
      ForEach-Object { "$($_.ProcessId) $($_.Name) $($_.CommandLine)" }
    Get-Process MossDL -ErrorAction Ignore | ForEach-Object { "window '$($_.MainWindowTitle)' responding=$($_.Responding)" }
    Get-WinEvent -FilterHashtable @{LogName='Application'; Level=2; StartTime=(Get-Date).AddMinutes(-3)} -ErrorAction Ignore |
      Select-Object -First 3 | ForEach-Object { $_.Message }
    Add-Type -AssemblyName System.Windows.Forms, System.Drawing
    $area = [System.Windows.Forms.SystemInformation]::VirtualScreen
    $image = New-Object System.Drawing.Bitmap $area.Width, $area.Height
    [System.Drawing.Graphics]::FromImage($image).CopyFromScreen($area.Location, [System.Drawing.Point]::Empty, $area.Size)
    $image.Save((Join-Path (Get-Location) '.test-artifacts/upgrade/desktop.png'))
    """
    done = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True, text=True, errors="replace")
    print((done.stdout + done.stderr)[-6000:], flush=True)
    logs = Path(os.environ["APPDATA"]) / "ai.transfer.manager" / "logs"
    for log in logs.glob("*.jsonl"):
        print(f"-- {log.name}\n{log.read_text(encoding='utf-8', errors='replace')[-2500:]}", flush=True)


class WindowsApp:
    def __init__(self, exe: Path) -> None:
        from playwright.sync_api import sync_playwright
        allow_debugging(exe.name)
        started = time.monotonic()
        self.process = subprocess.Popen([str(exe)])
        self.driver = sync_playwright().start()
        try:
            # Connects again each time: a connection made before the page exists never learns of it.
            self.page = poll(lambda: self.driver.chromium.connect_over_cdp(
                f"http://127.0.0.1:{DEBUG_PORT}").contexts[0].pages[0], 60, "no window")
            self.page.wait_for_function(f"(() => {{ {READY} }})()", timeout=60_000)
        except BaseException:
            describe_windows_desktop()
            self.quit()
            raise
        self.ready_seconds = time.monotonic() - started

    def call(self, method: str, **params):
        return self.page.evaluate(f"([method, params]) => {INVOKE}", [method, params])

    def drawing(self) -> int | str:
        return self.page.evaluate(DRAWS)

    def text(self) -> str:
        return self.page.evaluate("document.body.innerText")

    def screenshot(self, path: Path) -> None:
        self.page.screenshot(path=str(path))

    def quit(self) -> None:
        if self.driver:
            subprocess.run(["taskkill", "/PID", str(self.process.pid), "/T", "/F"], capture_output=True)
            self.driver.stop()
            self.driver = None
            time.sleep(2)


UNINSTALL_KEYS = [(root, key) for root in ("HKEY_CURRENT_USER", "HKEY_LOCAL_MACHINE")
                  for key in (r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
                              r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall")]


def windows_entries() -> list[dict]:
    import winreg
    entries = []
    for root, base in UNINSTALL_KEYS:
        try:
            parent = winreg.OpenKey(getattr(winreg, root), base)
        except FileNotFoundError:
            continue
        for index in range(winreg.QueryInfoKey(parent)[0]):
            key = winreg.OpenKey(parent, winreg.EnumKey(parent, index))
            values = {name: value for name, value, _ in (winreg.EnumValue(key, i) for i in range(winreg.QueryInfoKey(key)[1]))}
            if values.get("DisplayName") == "MossDL":
                entries.append(values)
    return entries


class Windows:
    has_driver = True

    def __init__(self, kind: str, old: Path, new: Path) -> None:
        self.name, self.old, self.new = kind, old, new
        self.versions = version_in(old.name), version_in(new.name)

    def _install(self, package: Path) -> None:
        if self.name == "nsis":
            run(package, "/S")
        else:
            run("msiexec", "/i", package, "/qn", "/norestart", ok=(0, 3010))

    def install_old(self) -> None:
        self._install(self.old)

    def upgrade(self, _app) -> None:
        self._install(self.new)

    def installed_version(self) -> str:
        return " and ".join(str(entry.get("DisplayVersion")) for entry in windows_entries())

    def _exe(self) -> Path:
        roots = [os.environ["LOCALAPPDATA"], os.environ["ProgramFiles"]]
        return next(p for p in (Path(root) / "MossDL" / "MossDL.exe" for root in roots) if p.is_file())

    def launch(self) -> WindowsApp:
        return WindowsApp(self._exe())

    def uninstall(self) -> None:
        if self.name == "nsis":
            folder = self._exe().parent
            run(folder / "uninstall.exe", "/S", f"_?={folder}")
        else:
            run("msiexec", "/x", self.new, "/qn", "/norestart", ok=(0, 3010))

    def leftovers(self) -> list[str]:
        left = [f"registry: {entry.get('DisplayVersion')}" for entry in windows_entries()]
        for root in (os.environ["LOCALAPPDATA"], os.environ["ProgramFiles"]):
            folder = Path(root) / "MossDL"
            # `_?=` keeps the uninstaller itself, which is how it can be waited for.
            left += [str(p) for p in folder.rglob("*") if p.is_file() and p.name != "uninstall.exe"][:10]
        return left

    def reset(self) -> None:
        subprocess.run(["taskkill", "/IM", "MossDL.exe", "/T", "/F"], capture_output=True)
        if windows_entries():  # leave a clean machine for the next installer
            self.new = self.new if self.installed_version() == self.versions[1] else self.old
            self.uninstall()


# --- Linux: WebKitGTK is driven through tauri-driver --------------------------

# Resolves once the window has drawn twice, or says that it stopped drawing.
DRAWS = """new Promise(done => {
  setTimeout(() => done(`nothing drawn in 10 s, visibility ${document.visibilityState}`), 10000);
  const started = performance.now();
  requestAnimationFrame(() => requestAnimationFrame(() => done(Math.round(performance.now() - started))));
})"""


class LinuxApp:
    def __init__(self, exe: Path) -> None:
        started = time.monotonic()
        self.driver = subprocess.Popen(["tauri-driver"])
        self.session = None
        try:
            options = {"browserName": "wry", "tauri:options": {"application": str(exe)}}
            poll(lambda: self._http("GET", "/status"), 20, "tauri-driver did not start")
            self.session = self._http("POST", "/session", {"capabilities": {"alwaysMatch": options}})["sessionId"]
            self._run("POST", "/timeouts", {"script": 60_000})
            poll(lambda: self._run("POST", "/execute/sync", {"script": READY, "args": []}), 60, "no page")
        except BaseException:
            self.quit()
            raise
        self.ready_seconds = time.monotonic() - started

    def _http(self, verb: str, path: str, body: dict | None = None):
        request = urllib.request.Request("http://127.0.0.1:4444" + path, method=verb,
                                         data=None if body is None else json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=90) as reply:
                return json.loads(reply.read())["value"]
        except urllib.error.HTTPError as error:
            raise RuntimeError(f"{path}: {error.read()[:600]!r}") from error

    def _run(self, verb: str, path: str, body: dict | None = None):
        return self._http(verb, f"/session/{self.session}{path}", body)

    def call(self, method: str, **params):
        script = f"const [method, params, done] = arguments; {INVOKE}.then(v => done({{v}}), e => done({{e: String(e)}}))"
        reply = self._run("POST", "/execute/async", {"script": script, "args": [method, params]})
        if "e" in reply:
            raise RuntimeError(f"{method}: {reply['e']}")
        return reply["v"]

    def drawing(self) -> int | str:
        return self._run("POST", "/execute/async", {"script": f"{DRAWS}.then(arguments[0])", "args": []})

    def text(self) -> str:
        return self._run("POST", "/execute/sync", {"script": "return document.body.innerText", "args": []})

    def screenshot(self, path: Path) -> None:
        # Of the whole screen, so that it also works when the window has stopped responding.
        subprocess.run(["import", "-window", "root", str(path)], check=True, timeout=30)

    def quit(self) -> None:
        if self.driver is None:
            return
        try:
            if self.session:
                self._run("DELETE", "")
        except (RuntimeError, OSError) as error:
            print(f"     the session was already closed: {error}")
        self.driver.kill()
        self.driver.wait(10)
        self.driver = None
        for name in ("WebKitWebDriver", "MossDL"):
            subprocess.run(["pkill", "-x", name], capture_output=True)
        time.sleep(2)


class Debian:
    name = "deb"
    has_driver = True

    def __init__(self, old: Path, new: Path) -> None:
        self.old, self.new = old, new
        self.versions = version_in(old.name), version_in(new.name)

    def install_old(self) -> None:
        run("sudo", "apt-get", "install", "-y", self.old)

    def upgrade(self, _app) -> None:
        run("sudo", "apt-get", "install", "-y", self.new)

    def installed_version(self) -> str:
        return run("dpkg-query", "-W", "-f", "${Version}", self._package())

    def _package(self) -> str:
        return run("dpkg-deb", "-f", self.new, "Package").strip()

    def launch(self) -> LinuxApp:
        return LinuxApp(Path("/usr/bin/MossDL"))

    def uninstall(self) -> None:
        run("sudo", "apt-get", "purge", "-y", self._package())

    def leftovers(self) -> list[str]:
        return [p for p in ("/usr/bin/MossDL", "/usr/lib/MossDL") if Path(p).exists()]

    def reset(self) -> None:
        subprocess.run(["pkill", "-x", "MossDL"], capture_output=True)


# --- macOS: no tool can drive WKWebView, so its database is checked instead -----

class MacApp:
    def __init__(self, bundle: Path) -> None:
        started = time.monotonic()
        self.data = Path.home() / "Library/Application Support/ai.transfer.manager/downloads.sqlite3"
        # Through Finder's way: macOS puts the name of whoever starts a program on its permission questions.
        run("open", bundle)
        self.pid = int(poll(lambda: run("pgrep", "-nx", "MossDL"), 20, "MossDL did not start"))
        try:
            script = Path(__file__).with_name("mac_window.swift")
            run("swift", script, self.pid, timeout=90)
            poll(self.data.is_file, 20, "no database")
        except BaseException:
            self.quit()
            raise
        self.ready_seconds = time.monotonic() - started

    def screenshot(self, path: Path) -> None:
        time.sleep(3)
        run("screencapture", "-x", path)

    def write_history(self, folder: Path, url: str) -> None:
        """What a person leaves behind: a setting, a finished and a paused download."""
        with sqlite3.connect(self.data) as db:
            row = db.execute("SELECT value_json FROM settings WHERE key='ui_settings'").fetchone()
            settings = json.loads(row[0]) if row else {}
            settings.setdefault("network", {})["connectionsPerFile"] = 3
            db.execute("INSERT OR REPLACE INTO settings VALUES ('ui_settings', ?, ?)", (json.dumps(settings), time.time()))
            for name in ("completed", "paused"):
                db.execute("INSERT INTO tasks (id, source_url, destination, display_name, state) VALUES (?, ?, ?, ?, ?)",
                           (name, f"{url}/{name}.bin", str(folder), f"{name}.bin", name))
        db.close()

    def read_history(self) -> tuple[int, dict[str, str], str]:
        db = sqlite3.connect(self.data)
        settings = json.loads(db.execute("SELECT value_json FROM settings WHERE key='ui_settings'").fetchone()[0])
        states = dict(db.execute("SELECT id, state FROM tasks"))
        health = db.execute("PRAGMA integrity_check").fetchone()[0]
        db.close()
        return settings["network"]["connectionsPerFile"], states, health

    def quit(self) -> None:
        def gone() -> bool:
            return subprocess.run(["kill", "-0", str(self.pid)], capture_output=True).returncode != 0
        if not gone():
            subprocess.run(["kill", str(self.pid)], capture_output=True)
            poll(gone, 20, "MossDL did not quit")


class Mac:
    name = "dmg"
    has_driver = False
    app = Path("/Applications/MossDL.app")

    def __init__(self, old: Path, new: Path) -> None:
        self.old, self.new = old, new
        self.versions = version_in(old.name), version_in(new.name)

    def _install(self, image: Path) -> None:
        mount = Path(tempfile.mkdtemp())
        run("hdiutil", "attach", image, "-readonly", "-nobrowse", "-mountpoint", mount, "-quiet")
        try:
            if self.app.exists():
                shutil.rmtree(self.app)
            run("ditto", mount / "MossDL.app", self.app)
        finally:
            run("hdiutil", "detach", mount, "-quiet")

    def install_old(self) -> None:
        self._install(self.old)

    def upgrade(self, app: MacApp) -> None:
        app.quit()  # Finder refuses to replace a running app
        self._install(self.new)

    def installed_version(self) -> str:
        return plistlib.loads((self.app / "Contents/Info.plist").read_bytes())["CFBundleShortVersionString"]

    def launch(self) -> MacApp:
        return MacApp(self.app)

    def uninstall(self) -> None:
        shutil.rmtree(self.app)

    def leftovers(self) -> list[str]:
        return [str(self.app)] if self.app.exists() else []

    def reset(self) -> None:
        subprocess.run(["pkill", "-x", "MossDL"], capture_output=True)


def for_this_system(old: Path, new: Path) -> list:
    if sys.platform == "win32":
        return [Windows("nsis", one(old, "*-setup.exe"), one(new, "*-setup.exe")),
                Windows("msi", one(old, "*.msi"), one(new, "*.msi"))]
    if sys.platform == "darwin":
        return [Mac(one(old, "*.dmg"), one(new, "*.dmg"))]
    return [Debian(one(old, "*.deb"), one(new, "*.deb"))]

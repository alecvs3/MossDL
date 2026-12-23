"""Install the published version, use it, upgrade it, and check that nothing was lost.

Runs the real installers and the real app, so it only starts on a CI machine that
is thrown away afterwards: python scripts/verify_upgrade.py <old dir> <new dir>
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import upgrade_platforms  # noqa: E402

SIZE = 24 * 1024 * 1024
BODY = bytes(range(256)) * (SIZE // 256)
SHOTS = Path(".test-artifacts/upgrade")


class Origin:
    """Serves one file with ranges; `delay` slows it down."""

    def __init__(self) -> None:
        self.delay = 0.0
        self.sent = 0
        origin = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args) -> None:
                return

            def do_HEAD(self) -> None:
                self.do_GET(body=False)

            def do_GET(self, body: bool = True) -> None:
                ranged = self.headers.get("Range", "")
                start, end = 0, SIZE - 1
                if ranged.startswith("bytes="):
                    first, _, last = ranged[6:].partition("-")
                    start, end = int(first), min(int(last or end), end)
                self.send_response(206 if ranged else 200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("ETag", '"v1"')
                self.send_header("Content-Length", str(end - start + 1))
                if ranged:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{SIZE}")
                self.end_headers()
                if not body:
                    return
                try:
                    for at in range(start, end + 1, 32768):
                        chunk = BODY[at:min(at + 32768, end + 1)]
                        self.wfile.write(chunk)
                        origin.sent += len(chunk)
                        time.sleep(origin.delay)
                except OSError:
                    self.close_connection = True

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        server.handle_error = lambda *args: None
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{server.server_port}"


class Report:
    def __init__(self) -> None:
        self.failed: list[str] = []

    def check(self, name: str, passed: object, detail: object = "") -> None:
        print(f"{'PASS' if passed else 'FAIL'} {name} {detail}", flush=True)
        if not passed:
            self.failed.append(name)


def wait_for(condition, seconds: float = 60) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.3)
    return False


def state(app, task_id: str) -> str | None:
    return next((t["state"] for t in app.call("list_tasks") if t["id"] == task_id), None)


def use_old_version(app, origin: Origin, folder: Path, report: Report) -> tuple[str, str]:
    app.call("ui_settings_update", settings={"network": {"connectionsPerFile": 3}})
    done = app.call("add_task", url=f"{origin.base}/done.bin", destination=str(folder))["id"]
    app.call("download_task", id=done)
    report.check("old version downloads", wait_for(lambda: state(app, done) == "completed"), state(app, done))
    origin.delay = 0.05
    half = app.call("add_task", url=f"{origin.base}/half.bin", destination=str(folder))["id"]
    app.call("download_task", id=half)
    started = origin.sent
    wait_for(lambda: origin.sent - started > SIZE // 3)
    app.call("pause_task", id=half)  # "Pause all" skips some downloads in 0.4.2
    report.check("old version pauses", wait_for(lambda: state(app, half) == "paused"), state(app, half))
    return done, half


def check_new_version(app, origin: Origin, folder: Path, ids: tuple[str, str], report: Report) -> None:
    done, half = ids
    settings = app.call("ui_settings_get")
    report.check("settings kept", settings["network"]["connectionsPerFile"] == 3, settings["network"]["connectionsPerFile"])
    report.check("finished download still listed", state(app, done) == "completed", state(app, done))
    report.check("paused download still paused", state(app, half) == "paused", state(app, half))
    origin.delay, origin.sent = 0.0, 0
    app.call("resume_task", id=half)
    report.check("paused download finishes", wait_for(lambda: state(app, half) == "completed"), state(app, half))
    print(f"     fetched {origin.sent / SIZE:.0%} of the file after resuming")
    started = time.monotonic()
    count = len(app.call("list_tasks"))  # the installer tested before this one leaves its downloads in the list
    shown = wait_for(lambda: f"{count} completed" in app.text().lower(), 15)
    report.check("window shows it finished", shown, f"after {time.monotonic() - started:.1f} s")
    for name in ("done.bin", "half.bin"):
        path = folder / name
        report.check(f"{name} has the right bytes", path.is_file() and path.read_bytes() == BODY)


def run(platform, origin: Origin, report: Report) -> None:
    folder = Path(tempfile.mkdtemp(prefix="mossdl-upgrade-"))
    before, after = platform.versions
    platform.install_old()
    report.check("old version installed", platform.installed_version() == before, platform.installed_version())
    app = platform.launch()
    try:
        ids = use_old_version(app, origin, folder, report)
        app.screenshot(SHOTS / f"{platform.name}-old.png")
        drawing = app.drawing()
        report.check("old window draws", isinstance(drawing, int), f"{drawing} ms")
        # The app is left open on purpose: that is how people upgrade.
        platform.upgrade(app)
        report.check("new version installed", platform.installed_version() == after, platform.installed_version())
        app.quit()
        app = platform.launch()
        print(f"     window ready in {app.ready_seconds:.1f} s")
        check_new_version(app, origin, folder, ids, report)
        app.screenshot(SHOTS / f"{platform.name}-new.png")
        drawing = app.drawing()
        report.check("new window draws", isinstance(drawing, int), f"{drawing} ms")
    finally:
        app.quit()
    platform.uninstall()
    report.check("uninstalled", platform.leftovers() == [], platform.leftovers())
    report.check("downloads left alone", (folder / "done.bin").is_file())


def run_without_driver(platform, origin: Origin, report: Report) -> None:
    folder = Path(tempfile.mkdtemp(prefix="mossdl-upgrade-"))
    before, after = platform.versions
    platform.install_old()
    report.check("old version installed", platform.installed_version() == before, platform.installed_version())
    subprocess.run(["screencapture", "-x", str(SHOTS / "before.png")], check=True)
    app = platform.launch()
    app.screenshot(SHOTS / f"{platform.name}-old.png")
    app.quit()
    app.write_history(folder, origin.base)
    platform.upgrade(app)
    report.check("new version installed", platform.installed_version() == after, platform.installed_version())
    app = platform.launch()
    print(f"     window ready in {app.ready_seconds:.1f} s")
    app.screenshot(SHOTS / f"{platform.name}-new.png")
    app.quit()
    setting, states, health = app.read_history()
    report.check("settings kept", setting == 3, setting)
    report.check("downloads kept", states == {"completed": "completed", "paused": "paused"}, states)
    report.check("database healthy", health == "ok", health)
    platform.uninstall()
    report.check("uninstalled", platform.leftovers() == [], platform.leftovers())


def main() -> int:
    if os.environ.get("CI") != "true":
        print("This replaces the installed MossDL, so it only runs on a CI machine.", file=sys.stderr)
        return 2
    SHOTS.mkdir(parents=True, exist_ok=True)
    report, origin = Report(), Origin()
    for platform in upgrade_platforms.for_this_system(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()):
        print(f"\n== {platform.name}: {' -> '.join(platform.versions)}", flush=True)
        try:
            (run if platform.has_driver else run_without_driver)(platform, origin, report)
        except (Exception, subprocess.TimeoutExpired) as error:  # the next installer is still worth testing
            report.check(f"{platform.name} ran to the end", False, f"{type(error).__name__}: {error}")
            platform.reset()
        origin.delay = 0.0
    print("\nfailed:", report.failed or "nothing")
    return 1 if report.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

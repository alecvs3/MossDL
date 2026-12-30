"""The Python engine is killed in the middle of a download: the window says so, and everything goes on."""

import os

import psutil

from .server import BODY, Files
from .session import Live


class Handler(Files):
    """The engine, not Rust, fetches the parts of a set."""

    files = {f"/slow.7z.00{n}": BODY[: 3 * 1024 * 1024] for n in (1, 2)}


def check(live: Live) -> None:
    wait, click = live.wait, live.click
    part = "slow.7z.001"

    def engines() -> list[psutil.Process]:
        # Only what this check's own window started.
        family = psutil.Process(live.ui.proc.pid).children(recursive=True)
        return [p for p in family if "python" in p.name().lower()]

    live.ready()
    live.add(part)
    wait("the engine downloads it", lambda: live.tasks()[part]["state"] == "downloading" and live.tasks()[part]["completed_bytes"] > 0 and engines(), 40, settle=True)
    row = f"row-{live.tasks()[part]['id']}"
    for engine in engines():
        engine.kill()
    if os.environ.get("MOSSDL_SCHEDULER") != "rust_direct":
        # Rust fetches the parts too, so nothing hangs on the engine.
        return wait("the download goes on without the engine", live.state(part, "completed"), 40)
    wait("the download is paused, with the reason", live.state(part, "paused"), 30, settle=True)
    assert "engine" in (live.tasks()[part]["paused_reason"] or ""), live.tasks()[part]["paused_reason"]
    live.shot("1_stopped")
    assert not engines(), "nothing should wake it by itself"

    live.add("alone.bin")
    wait("Rust goes on by itself", live.state("alone.bin", "completed"), 30)
    live.send(f'click id:"{row}" right')
    live.send("frame 2")
    click("ctx-resume")
    wait("a new engine takes it up", lambda: engines() and live.tasks()[part]["state"] in {"downloading", "completed"}, 40)
    wait("it completes", live.state(part, "completed"), 40, settle=True)
    live.shot("2_done")
    label = " ".join(e["label"] or "" for e in live.find("role:treeitem"))
    assert "alone.bin" in label and part in label, label
    # The list still follows the new engine.
    live.go("settings")
    shows = lambda: live.setting("ui_settings").get("appearance", {}).get("showSpeeds", True)
    click("stab-appearance")
    click("sw-showSpeeds")
    wait("settings are saved", lambda: shows() is False)

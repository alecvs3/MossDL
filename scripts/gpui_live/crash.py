"""MossDL crashes while drawing: a report without anything private, a window that offers it, and never a second such window."""

import os
from pathlib import Path

from verify_gpui_ui import GpuiDriverSession

from .session import Live

PRIVATE = ("host.test", "abc", "hunter2", str(Path.home()))


def ends(live: Live, ui: GpuiDriverSession, asked: Path, window: str, draws: str = "frame 4") -> None:
    asked.write_text(window, encoding="utf-8")
    try:
        ui.send(draws)
        ui.send("wait 4000")
    except (RuntimeError, OSError):
        pass  # The answer never comes: that is the crash.
    assert ui.proc.wait(20) != 0, "it ended as if nothing had happened"
    asked.unlink()


def check(live: Live) -> None:
    opened, asked, logs = live.folder / "opened.txt", live.folder / "panic.txt", live.folder / "logs"
    report, shown = logs / "crash-report.txt", logs / "crash-report.shown.txt"
    os.environ["MOSSDL_DRIVER_OPENED"], os.environ["MOSSDL_DRIVER_PANIC"] = str(opened), str(asked)
    live.restart()
    live.ready()
    assert not live.shown('id:"crash-text"')
    offers = lambda: opened.read_text(encoding="utf-8").count("crash-window") if opened.exists() else 0

    ends(live, live.ui, asked, "window")
    assert offers() == 1, "the crash window was not asked for once"
    text = report.read_text(encoding="utf-8")
    assert "a check asked for this" in text and "## Backtrace" in text and "crash.rs:" in text, text[:600]
    assert not [private for private in PRIVATE if private in text], text[:600]
    print("ok  a crash leaves one report without private words", flush=True)

    # The window a real crash opens, off-screen here.
    start = lambda: GpuiDriverSession(live.exe, data_dir=live.folder, size="640x520", extra=["--crash-report", str(report)])
    window = start()
    try:
        found = window.send('find id:"crash-message"')["elements"]
        assert found and "a check asked for this" in found[0]["label"], found
        window.screenshot("live_crash_1_window.png")
        window.send('click id:"crash-copy"')
        window.screenshot("live_crash_2_copied.png")
        assert live.clipboard.read_text(encoding="utf-8") == text
        assert shown.exists() and not report.exists(), "it still counts as not offered"
        print("ok  the crash window shows and copies it", flush=True)
        ends(live, window, asked, "crash", 'click id:"crash-copy"')
        assert offers() == 1 and not report.exists(), "a crash in the crash window asked for another one"
        print("ok  a crash in the crash window opens nothing", flush=True)
    finally:
        window.close()

    live.open()
    live.ready()
    live.send("frame 2")
    assert not live.shown('id:"crash-text"'), "it was offered already"
    ends(live, live.ui, asked, "window")
    live.open()
    live.ready()
    live.wait("a report nobody saw is offered at the next start", lambda: live.shown('id:"crash-text"'))
    live.shot("3_next_start")
    live.copy("")
    live.click("crash-banner-copy")
    assert "MossDL crash report" in live.clipboard.read_text(encoding="utf-8")
    live.click("crash-banner-dismiss")
    assert not live.shown('id:"crash-text"')
    log = lambda: "".join(file.read_text(encoding="utf-8") for file in logs.glob("*.jsonl"))
    live.wait("the crash is in the log", lambda: "ui:crash" in log())
    assert not [private for private in PRIVATE[:3] if private in log()], "something private went into the log"
    live.restart()
    live.ready()
    assert not live.shown('id:"crash-text"'), "it is offered twice"

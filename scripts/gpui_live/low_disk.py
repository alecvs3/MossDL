"""A file larger than the drive: the dialog, its Open folder and Retry, and Retry on the stopped row."""

import os

from .server import BODY, Files
from .session import Live


class Handler(Files):
    huge = True

    def reply(self, body: bool) -> None:
        if self.path.startswith("/huge/") and Handler.huge:
            self.send_response(200)
            self.send_header("Content-Length", str(10**15))
            self.send_header("Accept-Ranges", "bytes")
            return self.end_headers()
        super().reply(body)


def check(live: Live) -> None:
    log = live.folder / "opened.txt"
    os.environ["MOSSDL_DRIVER_OPENED"] = str(log)
    live.restart()
    wait, click, shown = live.wait, live.click, live.shown
    live.ready()
    live.add("huge/film.bin")
    task = wait("it stops for want of room", live.state("film.bin", "needs_user"), 40)
    assert task["user_action"] == "disk_space", task["user_action"]
    wait("the dialog says so", lambda: shown('id:"low-disk-retry"'), settle=True)
    live.shot("1_dialog")

    click("low-disk-folder")
    wait("Open folder opens the download folder", lambda: log.exists() and log.read_text(encoding="utf-8").startswith("open "))
    assert log.read_text(encoding="utf-8").strip().endswith("downloads"), log.read_text(encoding="utf-8")

    tries = live.tasks()["film.bin"]["revision"]
    click("low-disk-retry")
    wait("Retry tries again", lambda: live.tasks()["film.bin"]["revision"] > tries)
    wait("there is still no room, so it asks again", lambda: live.state("film.bin", "needs_user")() and shown('id:"low-disk-retry"'), 40, settle=True)
    click("modal-cancel")
    wait("Keep paused closes it", lambda: not shown('id:"low-disk-retry"'))
    assert live.tasks()["film.bin"]["state"] == "needs_user"

    Handler.huge = False  # As if room had been made.
    row = f'row-{live.tasks()["film.bin"]["id"]}'
    live.send(f'move id:"{row}"')
    live.send("frame 2")
    live.shot("2_row")
    click(f"retry-{row}")
    wait("with room, the row's Retry brings the file", live.state("film.bin", "completed"), 45, settle=True)
    assert next(live.folder.rglob("film.bin")).read_bytes() == BODY
    live.shot("3_done")

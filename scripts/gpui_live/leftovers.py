"""What no other check reaches: adding again, checksums, packages with a dead part."""

import hashlib
import os

from .server import BODY, Files
from .session import Live

PARTS = ("set.part1.rar", "set.part2.rar")


class Handler(Files):
    mended = False

    def reply(self, body: bool) -> None:
        if self.path.endswith(PARTS[1]) and not Handler.mended:
            return self.send_error(404)
        super().reply(body)


def check(live: Live) -> None:
    log = live.folder / "opened.txt"
    os.environ["MOSSDL_DRIVER_OPENED"] = str(log)
    live.ui.close()
    live.open()
    wait, send, click = live.wait, live.send, live.click

    def opened(what: str, name: str, step: str) -> None:
        wait(step, lambda: log.exists() and any(line.startswith(f"{what} ") and line.endswith(name) for line in log.read_text(encoding="utf-8").splitlines()))
        log.unlink()

    def row(name: str) -> str:
        return f'row-{live.tasks()[name]["id"]}'

    def toast_button(words: str) -> str:
        found = [e for e in live.find("role:button") if e["path"][-1].startswith("toast-action-")]
        return next((e["path"][-1] for e in found if words in (e["label"] or "")), "")

    live.ready()
    click("empty-add")
    assert live.shown('id:"add-url-submit"'), "the empty list's button opens the Add window"
    send("key escape")
    send("frame 2")
    live.add("one.bin")
    wait("one completes", live.state("one.bin", "completed"), settle=True)

    # The sum is the file's own.
    click(row("one.bin"), "right")
    click("ctx-details")
    send("frame 30")
    click("sheet-verify")
    wanted = hashlib.sha512(BODY).hexdigest()
    task = live.tasks()["one.bin"]["id"]
    wait("the SHA-512 sum is the file's", lambda: wanted in str(live.rows("SELECT integrity_json FROM tasks WHERE id=?", task)))
    send("frame 30")
    live.shot("1_sum")
    click("sheet-close")

    # A link that was added already, and still waits.
    live.add("slow/two.bin")
    wait("two downloads", live.state("two.bin", "downloading"))
    live.add("slow/two.bin")
    wait("it is there already", lambda: toast_button(""))
    live.shot("2_again")
    before = live.rows("SELECT COUNT(*) AS n FROM tasks")[0]["n"]
    click(toast_button("Add anyway"))
    wait("Add anyway adds it twice", lambda: live.rows("SELECT COUNT(*) AS n FROM tasks")[0]["n"] == before + 1)

    # A set whose second part is missing at first.
    live.copy(" ".join(f"{live.base}/{name}" for name in PARTS))
    send("key ctrl-n")
    send("frame 2")
    live.checked()
    click("add-url-submit")
    wait("one part is dead", lambda: len(live.tasks()) >= 4 and live.tasks()[PARTS[1]]["state"] == "failed", 45, settle=True)
    Handler.mended = True
    package = f'package-{live.tasks()[PARTS[0]]["package_key"]}'
    click(package, "right")
    live.shot("3_package")
    click("ctx-retry")
    wait("the package's Retry brings it", live.state(PARTS[1], "completed"), 45, settle=True)
    live.keep_archive()
    click(package, "right")
    click("ctx-folder")
    opened("open", "set", "the package's folder opens")
    live.copy("")

"""Another folder for a download: while it runs, to another drive when there is one, and when it is complete."""

import json
import os
import shutil
from pathlib import Path

from .server import BODY
from .session import Live

ROOT = Path(__file__).resolve().parents[2]


def check(live: Live) -> None:
    wait = live.wait
    task = lambda name: live.tasks()[name]
    names = lambda folder: sorted(path.name for path in folder.glob("*"))
    answer = live.folder / "chosen.txt"
    os.environ["MOSSDL_DRIVER_FOLDER"] = str(answer)
    live.restart()
    live.ready()
    send = live.send

    def move(name: str, folder: Path) -> None:
        answer.write_text(str(folder), encoding="utf-8")
        send(f'click id:"row-{task(name)["id"]}"')
        send("key f6")

    def goes_on(what: str, name: str, folder: Path) -> None:
        before = task(name)["completed_bytes"]
        move(name, folder)
        wait(what, lambda: task(name)["destination"] == str(folder) and task(name)["state"] == "downloading")
        parts = lambda: [part for part in names(folder) if part.endswith(".part.ranges.json")]
        wait("and its part is there", parts)
        # With one connection the part grows from the start, so its length is what is saved.
        part = folder / parts()[0]
        ranges = json.loads(part.read_text(encoding="utf-8")).get("ranges")
        saved = sum(end - start for start, end in ranges) if ranges else part.with_name(f"{name}.part").stat().st_size
        assert saved >= before > 0, f"it began again: {saved} of {before} bytes"

    here = live.folder / "same drive"
    # The data of the check is in the temporary folder; the project is often on another drive.
    there = ROOT / "scratch" / f"move-check-{live.folder.name}"
    try:
        live.add("slow.bin")
        wait("bytes arrive", lambda: task("slow.bin")["state"] == "downloading" and task("slow.bin")["completed_bytes"] > 500_000)
        old = Path(task("slow.bin")["destination"])
        goes_on("F6 moves a running download, which goes on", "slow.bin", here)
        live.shot("1_running")
        assert names(old) == [], f"left behind: {names(old)}"
        print(f"    to another drive: {there.drive != here.drive}")
        goes_on("and to a folder of the project", "slow.bin", there)
        wait("it is complete there", lambda: task("slow.bin")["state"] == "completed", 60)
        assert (there / "slow.bin").read_bytes() == BODY, "the file is not the one of the server"
        assert names(there) == ["slow.bin"] and names(here) == [], f"{names(there)} {names(here)}"

        (here / "slow.bin").write_text("theirs", encoding="utf-8")
        move("slow.bin", here)
        wait("a taken name is refused and said", lambda: any("already exists" in (found["label"] or "") for found in live.find('role:"Alert"') + live.find('role:"Status"')))
        assert names(there) == ["slow.bin"]
        (here / "slow.bin").unlink()
        send(f'click id:"row-{task("slow.bin")["id"]}" right')
        send("frame 3")
        live.shot("2_menu")
        live.click("ctx-moveto")
        wait("the menu moves a complete one", lambda: names(here) == ["slow.bin"] and task("slow.bin")["destination"] == str(here))
        send("wait 1500")
        live.shot("3_moved")
        assert (here / "slow.bin").read_bytes() == BODY and task("slow.bin")["state"] == "completed"
    finally:
        shutil.rmtree(there, ignore_errors=True)

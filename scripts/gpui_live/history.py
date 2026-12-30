"""The History page: what is listed, details, search, filters, download again, remove and clear."""

import json

from .server import BODY
from .session import Live

DONE = ("alpha.bin", "set.part1.zip", "set.part2.zip")


def check(live: Live) -> None:
    tasks, wait = live.tasks, live.wait

    def listed() -> list[str]:
        return [row["label"] for row in live.find("role:treeitem") if row["path"][-1].startswith("hist-row-")]

    def row(name: str) -> int:
        at = [ix for ix, label in enumerate(listed()) if label.startswith(name)]
        assert at, f"{name} is not on the page: {listed()}"
        return at[0]

    def menu(name: str, entry: str) -> None:
        live.click(f"hist-row-{row(name)}", "right")
        live.click(f"hist-menu-{entry}")

    def recorded() -> set[str]:
        return {json.loads(entry["record_json"])["display_name"] for entry in live.rows("SELECT record_json FROM download_history")}

    def details(name: str) -> str:
        live.click(f"hist-expand-{row(name)}")
        text = wait(f"details of {name}", lambda: (t := live.label(f"hist-details-{row(name)}")) and "Loading" not in t and t)
        assert text.endswith(" steps"), text
        return text

    live.ready()
    live.go("history")
    assert listed() == [], listed()
    live.go("downloads")
    for name in ("gone.bin", *DONE):
        live.add(name)
    for name in DONE:
        wait(f"{name} completes", live.state(name, "completed"))
    wait("gone.bin fails", live.state("gone.bin", "failed"), 45)
    live.keep_archive()

    live.go("history")
    expected = {"alpha.bin, completed", "gone.bin, failed"}
    wait("finished and failed downloads are listed, parts as one package", lambda: expected < set(listed()) and len(listed()) == 3)
    live.shot("1_list")
    live.click(f"hist-expand-{row('set')}")
    wait("a package opens into its parts", lambda: len(listed()) == 5)
    live.click(f"hist-expand-{row('set')}")
    wait("and closes again", lambda: len(listed()) == 3)

    # The engine writes no steps for a download its Rust side did alone; the page then says so.
    print(f"    alpha.bin: {details('alpha.bin')}")
    assert details("gone.bin") != "0 steps", "a failure must say what happened"
    live.send("frame 10")
    live.shot("2_details")
    live.click(f"hist-expand-{row('alpha.bin')}")
    live.click(f"hist-expand-{row('gone.bin')}")

    live.fill("history-search", "ALPHA")
    wait("search", lambda: listed() == ["alpha.bin, completed"])
    live.send("key ctrl-a")
    live.send("key backspace")
    wait("an empty search shows everything", lambda: len(listed()) == 3)
    counts = {name: live.label(f"hfilt-{name}") for name in ("all", "completed", "failed", "cancelled")}
    assert counts == {"all": "All, 4", "completed": "Completed, 3", "failed": "Failed, 1", "cancelled": "Cancelled, 0"}, counts
    live.click("hfilt-failed")
    wait("the Failed filter", lambda: listed() == ["gone.bin, failed"])
    live.click("hfilt-all")

    file = next(live.folder.rglob("alpha.bin"))
    file.unlink()
    menu("alpha.bin", "retry")
    wait("Download again", lambda: file.exists() and live.state("alpha.bin", "completed")())
    assert file.read_bytes() == BODY, f"wrong bytes in {file}"

    # Clear completed: gone from History, still in Downloads.
    wait("it is back in History", lambda: "alpha.bin, completed" in listed(), 10)
    kept = set(tasks())
    live.click(f"hist-row-{row('gone.bin')}")
    live.click("history-clear-completed")
    wait("Clear completed empties only the finished ones", lambda: listed() == ["gone.bin, failed"])
    assert not recorded() & set(DONE), recorded()
    assert set(tasks()) == kept, "Clear must not touch Downloads"
    live.shot("3_cleared")
    live.go("downloads")
    assert live.shown(f'id:"row-{tasks()["alpha.bin"]["id"]}"'), "a cleared download vanished from Downloads"

    live.go("history")
    menu("gone.bin", "delete")
    wait("Delete takes it from History and Downloads", lambda: listed() == [] and "gone.bin" not in tasks())
    live.restart()
    live.ready()
    live.go("history")
    live.send("wait 1500")
    assert listed() == [], f"cleared entries came back after a restart: {listed()}"
    print("ok  cleared entries stay away after a restart")

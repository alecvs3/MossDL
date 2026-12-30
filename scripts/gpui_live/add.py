"""The Add download window: checks, names, folders, lists, pages, archive parts and downloads that are already there."""

from .server import BODY, Files
from .session import Live


LISTING = """<html><head><title>Index of /files/</title></head><body><h1>Index of /files/</h1><hr><pre><a href="../">../</a>
<a href="tree1.bin">tree1.bin</a>    01-Jan-2026 10:00    6291456
<a href="tree2.bin">tree2.bin</a>    01-Jan-2026 10:00    6291456
</pre><hr></body></html>"""


class Handler(Files):
    pages = {"/site/": "<html><head><title>My page</title></head><body><a href='/one.bin'>one</a></body></html>", "/files/": LISTING}
    redirects = {"/moved.bin": "/target.bin"}


def check(live: Live) -> None:
    ui, shown, tasks, state = live.ui, live.shown, live.tasks, live.state
    submit = 'id:"add-url-submit"'

    def open_with(*names: str) -> None:
        live.copy(" ".join(f"{live.base}/{name}" for name in names))
        ui.send("key ctrl-n")
        ui.send("frame 2")
        live.checked()

    live.ready()

    # Enter before the answer: added once, when the check is done.
    ui.send("key ctrl-n")
    ui.send(f'type "{live.base}/early.bin"')
    ui.send("key enter")
    ui.send("key enter")
    early = live.wait("an early Enter waits for the check, then adds", state("early.bin", "completed"), 40.0, settle=True)
    assert len(live.rows("SELECT id FROM tasks")) == 1, "added more than once"
    assert not shown(submit), "the window stayed open"

    # Name and folder for this download only.
    other = live.folder / "other place"
    before = live.setting("ui_settings")
    open_with("named.bin")
    live.shot("1_file")
    assert live.find('id:"add-clear"'), "the copied link was not filled in"
    live.fill("add-name", "mine.bin")
    live.fill("add-folder", str(other))
    ui.send("key enter")
    live.wait("a download with its own name and folder", state("named.bin", "completed"), 40.0)
    assert (other / "mine.bin").read_bytes() == BODY, sorted(path.name for path in other.rglob("*"))
    assert live.setting("ui_settings") == before, "the usual folder changed"

    # The same link again.
    count = len(live.rows("SELECT id FROM tasks"))
    open_with("early.bin")
    ui.send("key enter")
    live.wait("a known link says so", lambda: "Already" in str(live.find('id:"toast-pill"')) or shown('id:"toast-action-0"'))
    live.shot("2_known")
    assert len(live.rows("SELECT id FROM tasks")) == count, "it was added again unasked"
    assert live.rows("SELECT state FROM tasks WHERE id=?", early["id"])[0]["state"] == "completed", "it was started again unasked"
    ui.send('click id:"toast-action-1"')
    live.wait("and is downloaded again when asked", lambda: len(live.rows("SELECT id FROM tasks WHERE state='completed'")) == count + 1, 40.0)

    # A list: one unticked, a page left out, a dead link.
    open_with("list1.bin", "list2.bin", "site/", "list3.bin")
    live.shot("3_list")
    live.click("add-tick-1")
    ui.send(f"click {submit}")
    live.wait("a list", lambda: state("list1.bin", "completed")() and state("list3.bin", "completed")(), 40.0)
    assert "list2.bin" not in tasks(), "an unticked link was added"

    # A web page: saved as HTML with the second button, opened in Explore with Enter.
    open_with("site/")
    live.shot("4_page")
    assert shown('id:"add-explore"'), "no way to Explore"
    ui.send(f"click {submit}")
    live.wait("a page saved as HTML", lambda: any(b"My page" in path.read_bytes() for path in live.folder.rglob("*.html")), 40.0)
    open_with("site/")
    ui.send("key enter")
    live.wait("Enter opens the page in Explore", lambda: not shown(submit) and shown('id:"explore-check-2"'), 30.0)
    live.shot("5_explore")
    live.go("downloads")

    # A folder: only the ticked file.
    open_with("files/")
    live.wait("a folder lists its files", lambda: shown('id:"add-tick-all"'), 30.0)
    live.shot("7_folder")
    names = [live.label(f"add-name-{n}") for n in range(4)]
    live.click(f"add-file-{names.index('tree1.bin')}")
    ui.send(f"click {submit}")
    live.wait("the ticked file of a folder", lambda: any(path.name == "tree2.bin" for path in live.folder.rglob("*.bin")), 40.0)
    ui.send("wait 1500")
    assert not list(live.folder.rglob("tree1.bin*")), "an unticked file was downloaded"

    # Archive parts share a folder of their own.
    open_with("Film.part1.rar", "Film.part2.rar")
    live.shot("6_parts")
    live.click("add-extract")
    ui.send(f"click {submit}")
    live.wait("archive parts", lambda: state("Film.part1.rar", "completed")() and state("Film.part2.rar", "completed")(), 60.0)
    folders = {path.parent.name for path in live.folder.rglob("Film.part*.rar")}
    assert folders == {"Film"}, f"parts are in {folders}"
    live.wait("the parts share one row", lambda: shown('label:"Select Film (2 parts)"'))
    live.shot("8_package")

    # Without the window.
    live.copy(f"{live.base}/quick.bin")
    ui.send("key ctrl-shift-v")
    live.wait("Ctrl+Shift+V", state("quick.bin", "completed"), 40.0)

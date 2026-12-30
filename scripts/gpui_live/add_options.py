"""The Add window: unpacking and deleting the parts, a link added although its check failed, and the shortcuts
no other check presses."""

from .archives import halves, packed
from .server import Files
from .session import Live


class Handler(Files):
    broken = True
    files = {**halves("spent", packed({"inside.txt": b"inside\n" * 300})), **halves("kept", packed({"kept.txt": b"kept\n" * 300}))}

    def reply(self, body: bool) -> None:
        if self.path.startswith("/flaky/") and Handler.broken:
            self.close_connection = True
            return
        super().reply(body)


def check(live: Live) -> None:
    wait, click, shown, send = live.wait, live.click, live.shown, live.send
    live.ready()

    def on_disk(name: str) -> bool:
        return any(live.folder.rglob(name))

    def add_set(name: str, delete: bool) -> None:
        live.copy(f"{live.base}/{name}.zip.001 {live.base}/{name}.zip.002")
        send("key ctrl-n")
        send("frame 2")
        live.checked()
        if not shown('id:"add-delete-parts"'):
            click("add-extract")
        if live.find('id:"add-delete-parts"')[0]["checked"] != delete:
            click("add-delete-parts")
        live.shot(f"1_{name}")
        click("add-url-submit")
        live.copy("")

    add_set("spent", True)
    wait("the set unpacks", lambda: on_disk("inside.txt"), 45)
    wait("its parts are deleted", lambda: not on_disk("spent.zip.00*"), 30, settle=True)
    add_set("kept", False)
    wait("the next set unpacks", lambda: on_disk("kept.txt"), 45, settle=True)
    send("wait 2000")
    assert on_disk("kept.zip.001") and on_disk("kept.zip.002"), "the parts are gone although they were to stay"
    print("ok  unticked, the parts stay")

    send("key ctrl-n")
    send("frame 2")
    send(f'type "{live.base}/flaky/later.bin"')
    live.checked()
    # The engine answers this with a warning; the "Add anyway" button is for when it cannot answer at all.
    live.send("wait 500")
    live.shot("2_failed")
    Handler.broken = False
    click("add-url-submit")
    wait("it is added all the same and downloads", live.state("later.bin", "completed"), 45, settle=True)

    live.go("settings")
    send("key ctrl-o")
    send("frame 3")
    assert shown('id:"add-url-submit"'), "Ctrl+O does not open the Add window"
    send("key escape")
    send("frame 2")
    send("key ctrl-4")
    send("frame 3")
    live.shot("3_ctrl4")
    print("ok  Ctrl+O and Ctrl+4")
    consoles = lambda: [e["path"][-1] for e in live.find("role:button") if "log" in e["path"][-1]]
    before = consoles()
    send("key ctrl-`")
    send("frame 3")
    live.shot("4_logs")
    assert set(consoles()) - set(before), "Ctrl+` does not open the logs"
    print("ok  Ctrl+` opens the logs", sorted(set(consoles()) - set(before)))

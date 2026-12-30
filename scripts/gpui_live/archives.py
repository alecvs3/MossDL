"""Archives: "extract now?", archives inside archives, looking in before the download, and single files from a ZIP."""

import io
import os
import zipfile
from pathlib import Path

from .server import BODY, Files
from .session import Live


def packed(files: dict[str, bytes]) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return data.getvalue()


def halves(name: str, data: bytes) -> dict[str, bytes]:
    """Only sets of several parts are asked about."""
    middle = len(data) // 2
    return {f"/{name}.zip.001": data[:middle], f"/{name}.zip.002": data[middle:]}


INNER = packed({"deep.txt": b"deep\n" * 300})


class Handler(Files):
    files = {
        **halves("outer", packed({"readme.txt": b"hello\n", "inner.zip": INNER})),
        **halves("keep", packed({"kept.txt": b"kept\n"})),
        "/slow.zip": packed({"docs/one.txt": b"one\n" * 200, "docs/two.txt": b"two\n" * 200, "big.bin": BODY}),
    }


def unpack_into(live: Live, folder: Path) -> None:
    """The engine looks for archives inside only in a folder that belongs to one download."""
    from engine.db import TaskStore

    live.ui.close()
    store = TaskStore(live.folder / "downloads.sqlite3")
    settings = store.get_setting("ui_settings")
    settings["general"]["extractPath"] = str(folder)
    store.set_setting("ui_settings", settings)
    store.db.close()
    live.open()


def check(live: Live) -> None:
    wait, click, find = live.wait, live.click, live.find
    chosen, answer = live.folder / "chosen", live.folder / "folder.txt"
    chosen.mkdir()
    answer.write_text(str(chosen), encoding="utf-8")
    os.environ["MOSSDL_DRIVER_FOLDER"] = str(answer)
    unpack_into(live, live.folder / "unpacked")
    live.ready()

    def menu(name: str, entry: str) -> None:
        live.send(f'click id:"row-{live.tasks()[name]["id"]}" right')
        live.send("frame 2")
        click(entry)

    def on_disk(name: str) -> bool:
        return any(live.folder.rglob(name))

    live.add("keep.zip.001")
    live.add("keep.zip.002")
    wait("it asks whether to extract", lambda: live.shown('id:"choice-keep"'), 30)
    live.shot("1_choice")
    click("choice-keep")
    wait("the question is gone", lambda: not live.shown('id:"choice-keep"'))
    assert not on_disk("kept.txt")

    live.add("outer.zip.001")
    live.add("outer.zip.002")
    wait("it asks again for the next one", lambda: live.shown('id:"choice-extract"'), 30)
    click("choice-extract")
    wait("it unpacks", lambda: on_disk("readme.txt") and on_disk("inner.zip"), 30, settle=True)
    live.shot("2_unpacked")
    keys = {task["package_key"] for name, task in live.tasks().items() if name.startswith("outer")}
    assert len(keys) == 1, keys
    live.send(f'click id:"package-{keys.pop()}" right')
    live.send("frame 2")
    click("ctx-inside")
    wait("the archive inside is listed", lambda: live.shown('id:"inner-archive-0"'))
    live.shot("2_inside")
    assert live.label("inner-archive-0") == "inner.zip"
    click("archive-unpack-inside")
    wait("the archive inside unpacks too", lambda: on_disk("deep.txt"), 30)
    wait("the window closes", lambda: not live.shown('id:"archive-unpack-inside"'))

    live.add("slow.zip")
    wait("the ZIP is downloading", live.state("slow.zip", "downloading"), settle=True)
    menu("slow.zip", "ctx-pause")
    wait("paused", live.state("slow.zip", "paused"), settle=True)
    menu("slow.zip", "ctx-preview")
    wait("its files are listed", lambda: live.shown('id:"archive-file-2"'))
    click(f"archive-file-{[live.label(f'archive-file-{n}') for n in range(3)].index('docs/two.txt')}")
    live.shot("3_contents")
    click("archive-take")
    wait("only that file is fetched", lambda: (chosen / "docs" / "two.txt").is_file())
    assert (chosen / "docs" / "two.txt").read_bytes() == b"two\n" * 200
    assert [p.name for p in chosen.rglob("*") if p.is_file()] == ["two.txt"]
    live.send("frame 2")
    live.shot("4_taken")

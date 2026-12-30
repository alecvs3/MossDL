"""A damaged archive stops, and unpacks again once the file is whole: in its own folder, or in a chosen one."""

import io
import os
import zipfile
from pathlib import Path

from .server import Files
from .session import Live

TEXT = b"whole again\n" * 500


def packed(name: str) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr(name, TEXT)
    return data.getvalue()


WHOLE = {"again.zip": packed("again.txt"), "elsewhere.zip": packed("elsewhere.txt")}


class Handler(Files):
    files = {f"/{name}": data.replace(b"whole", b"WHOLE", 1) for name, data in WHOLE.items()}


def check(live: Live) -> None:
    from .dialogs import unpack_by_itself

    chosen, answer = live.folder / "chosen", live.folder / "folder.txt"
    chosen.mkdir()
    answer.write_text(str(chosen), encoding="utf-8")
    os.environ["MOSSDL_DRIVER_FOLDER"] = str(answer)
    unpack_by_itself(live)
    live.ready()
    for name, entry in (("again.zip", "ctx-unpackagain"), ("elsewhere.zip", "ctx-unpackelsewhere")):
        live.add(name)
        task = live.wait(f"{name} stops because it is damaged",
                         lambda: (t := live.tasks().get(name)) and t["stage"] == "archive_failed" and t, 60, settle=True)
        file = next(path for path in Path(task["destination"]).rglob(name))
        file.write_bytes(WHOLE[name])
        live.send(f'click id:"row-{task["id"]}" right')
        live.send("frame 2")
        live.shot(name.split(".")[0])
        live.click(entry)
        inside = name.replace(".zip", ".txt")
        root = chosen if name == "elsewhere.zip" else live.folder
        live.wait(f"{name} unpacks", lambda: any(path.read_bytes() == TEXT for path in root.rglob(inside)), 40)

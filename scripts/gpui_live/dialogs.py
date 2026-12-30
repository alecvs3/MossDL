"""The questions: remove with files, clear completed, a full drive, an archive's password."""

import shutil
import struct
import zlib

from .server import Files
from .session import Live

PASSWORD = "moss-42"
SECRET = b"unpacked\n" * 200


def locked_zip(name: str, data: bytes, password: str) -> bytes:
    """A zip with the old zip encryption, which Python can read but not write."""
    table = [0] * 256
    for n in range(256):
        value = n
        for _ in range(8):
            value = (value >> 1) ^ (0xEDB88320 if value & 1 else 0)
        table[n] = value
    keys = [0x12345678, 0x23456789, 0x34567890]

    def turn(byte: int) -> None:
        keys[0] = (keys[0] >> 8) ^ table[(keys[0] ^ byte) & 0xFF]
        keys[1] = ((keys[1] + (keys[0] & 0xFF)) * 134775813 + 1) & 0xFFFFFFFF
        keys[2] = (keys[2] >> 8) ^ table[(keys[2] ^ (keys[1] >> 24)) & 0xFF]

    for byte in password.encode():
        turn(byte)
    crc = zlib.crc32(data)
    sealed = bytearray()
    for byte in bytes(11) + bytes([crc >> 24]) + data:
        mask = (keys[2] | 2) & 0xFFFF
        sealed.append(byte ^ (((mask * (mask ^ 1)) >> 8) & 0xFF))
        turn(byte)
    label = name.encode()
    facts = struct.pack("<HHHHHIIIHH", 20, 1, 0, 0, 0x5C21, crc, len(sealed), len(data), len(label), 0)
    entry = b"PK\x03\x04" + facts + label + bytes(sealed)
    listing = b"PK\x01\x02" + struct.pack("<H", 20) + facts + struct.pack("<HHHII", 0, 0, 0, 0, 0) + label
    return entry + listing + b"PK\x05\x06" + struct.pack("<HHHHIIH", 0, 0, 1, 1, len(listing), len(entry), 0)


class Handler(Files):
    files = {"/locked.zip": locked_zip("inside.txt", SECRET, PASSWORD)}
    # What the server says /big.bin measures; 0 serves the ordinary file.
    pretend = 0

    def send_file(self, data: bytes, body: bool) -> None:
        if self.path != "/big.bin" or not Handler.pretend:
            return super().send_file(data, body)
        wanted = self.headers.get("Range")
        start, end = 0, Handler.pretend - 1
        if wanted:
            first, last = wanted.removeprefix("bytes=").split("-")
            start, end = int(first), min(int(last or end), end)
        self.send_response(206 if wanted else 200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        if wanted:
            self.send_header("Content-Range", f"bytes {start}-{end}/{Handler.pretend}")
        self.end_headers()
        if body:
            # Enough for a look at the start; nobody may really download this.
            self.wfile.write(data[: min(end - start + 1, 65536)])
            self.close_connection = end - start >= 65536


def take_from_bin(folder: str) -> list[str]:
    """Takes this check's own files out of the Recycle Bin again, and names them."""
    import subprocess
    from pathlib import Path

    who = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, check=True).stdout
    names = []
    for info in Path(f"{Path(folder).drive}\\$Recycle.Bin", who.strip().split('"')[-2]).glob("$I*"):
        original = info.read_bytes()[28:].decode("utf-16-le", errors="ignore").rstrip("\0")
        if original.lower().startswith(folder.lower() + "\\"):
            info.with_name("$R" + info.name[2:]).unlink()
            info.unlink()
            names.append(Path(original).name)
    return names


def unpack_by_itself(live: Live) -> None:
    from engine.db import TaskStore

    live.ui.close()
    store = TaskStore(live.folder / "downloads.sqlite3")
    settings = store.get_setting("ui_settings")
    settings["general"]["autoExtractArchives"] = True
    store.set_setting("ui_settings", settings)
    store.db.close()
    live.open()


def check(live: Live) -> None:
    live.ready()
    folder = live.folder.resolve()

    # Remove: the file goes to the Recycle Bin, also when a running download goes with it.
    live.add("done.bin")
    done = live.wait("a download completes", live.state("done.bin", "completed"), 40.0, settle=True)
    live.wait("History has it", lambda: live.rows("SELECT task_id FROM download_history WHERE task_id=?", done["id"]))
    live.add("slow.bin")
    live.wait("another one runs", live.state("slow.bin", "downloading"), 30.0, settle=True)
    live.send("key ctrl-a")
    live.send("key delete")
    live.send("frame 2")
    live.shot("1_remove")
    assert live.tasks(), "removed without asking"
    live.send("key enter")
    live.wait("both leave the list", lambda: not live.tasks())
    live.wait("no file is left", lambda: not list((folder / "downloads").rglob("*.bin*")))
    assert take_from_bin(str(folder)) == ["done.bin"], "only the finished file belongs in the Recycle Bin"
    print("ok  the finished file was in the Recycle Bin", flush=True)
    live.wait("History forgets it", lambda: not live.rows("SELECT task_id FROM download_history WHERE task_id=?", done["id"]))

    # A drive without room. The limit for one file is 50 GB, so a very empty drive cannot be filled.
    size = shutil.disk_usage(folder).free + 1024**3
    if size > 49 * 1024**3:
        print("NOT CHECKED: this drive has too much room to look full")
    else:
        Handler.pretend = size
        live.add("big.bin")
        live.wait("a full drive is told", lambda: live.shown('id:"low-disk-retry"'), 30.0)
        live.shot("2_full")
        live.click("modal-cancel")
        live.send("wait 3500")
        assert not live.shown('id:"low-disk-retry"'), "it came back unasked"
        Handler.pretend = 0
        live.send('click id:"nav-downloads"')
        live.send("key ctrl-a")
        live.click("tb-resume")
        live.wait("with room it downloads", live.state("big.bin", "completed"), 60.0, settle=True)

    # An archive with a password: a wrong one first.
    unpack_by_itself(live)
    live.ready()
    live.add("locked.zip")
    locked = live.wait("the archive asks", lambda: (t := live.tasks().get("locked.zip")) and t["stage"] == "archive_needs_user" and t, 60.0, settle=True)
    row = f'id:"row-{locked["id"]}"'
    live.shot("3_locked")
    for password, name in (("wrong", "4_password"), (PASSWORD, "5_again")):
        live.send(f"click {row} right")
        live.send("frame 2")
        live.click("ctx-password")
        live.send(f'type "{password}"')
        live.send("wait 700")
        live.shot(name)
        live.click("password-submit")
        live.wait("the dialog closes", lambda: not live.shown('id:"password-submit"'), 15.0)
        if password != PASSWORD:
            detail = lambda: live.tasks()["locked.zip"]
            live.wait("a wrong password is noticed", lambda: "incorrect" in str(detail()["stage_detail_json"]) and detail()["stage"] == "archive_needs_user", 40.0, settle=True)
    live.wait("the right one unpacks it", lambda: any(path.read_bytes() == SECRET for path in folder.rglob("inside.txt")), 40.0, settle=True)

    # Clear, without being asked again.
    live.send("key ctrl-shift-l")
    live.send("frame 2")
    live.shot("6_clear")
    live.click("clr-dont-ask")
    live.send("key enter")
    live.wait("the list is cleared", lambda: not live.tasks())
    live.wait("and will not ask again", lambda: (live.setting("ui_settings") or {}).get("general", {}).get("confirmClear") is False)

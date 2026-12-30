"""The engine's site icons beside downloads, kind and number of a package's files, and the order of the list after a restart.

The icon is in the engine's own cache from the start: nothing outside this computer is asked."""

import json
import struct
import time
import zlib

from .server import Files
from .session import Live


class Handler(Files):
    """Also is the site icons.test, which the app reaches through this server as its proxy."""

    def reply(self, body: bool) -> None:
        self.path = self.path.removeprefix("http://icons.test")
        super().reply(body)


def green_icon() -> bytes:
    """16 × 16 green, as an .ico file with a PNG in it."""
    chunk = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    rows = (b"\0" + b"\x20\xc0\x40\xff" * 16) * 16
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 16, 16, 8, 6, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")
    return struct.pack("<HHHBBBBHHII", 0, 1, 1, 16, 16, 0, 0, 1, 32, len(png), 22) + png


def check(live: Live) -> None:
    wait = live.wait
    live.ready()
    cache = live.folder / "favicons"
    cache.mkdir(exist_ok=True)
    (cache / "icons.test.bin").write_bytes(green_icon())
    (cache / "icons.test.json").write_text(json.dumps({"mime": "image/x-icon", "checked_at": time.time()}), encoding="utf-8")

    live.add("small.bin")
    for link in ("http://icons.test/slow.bin", "http://icons.test/album.part1.rar http://icons.test/album.part2.rar"):
        live.copy(link)
        live.send("key ctrl-n")
        live.send("frame 2")
        live.checked()
        live.click("add-url-submit")
        wait("the link is taken", lambda: not live.shown('id:"add-url-submit"'))
    wait("all are listed", lambda: len(live.tasks()) == 4)

    def kept(name: str) -> dict:
        file = live.folder / name
        return json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}

    wait("the icon has arrived and is remembered", lambda: kept("site_icons.json").get("icons.test", {}).get("icon"), 60.0)
    assert set(kept("site_icons.json")) == {"icons.test"}, "a local address was looked up"
    live.send("frame 3")
    live.shot("1_icon")

    live.click("colhdr-downloads-size")
    live.click("colhdr-downloads-size")
    wait("the order is remembered", lambda: (kept("columns.json").get("sort") or {}).get("column") == "size")
    order = kept("columns.json")["sort"]
    live.restart()
    wait("the list is back", lambda: len(live.tasks()) == 4 and live.shown('id:"downloads-table"'))
    live.send("frame 3")
    live.shot("2_restarted")
    # One more click goes on from the kept order instead of starting anew.
    live.click("colhdr-downloads-size")
    wait("the kept order was in use", lambda: kept("columns.json").get("sort") != order)
    print("before, after:", order, kept("columns.json").get("sort"))

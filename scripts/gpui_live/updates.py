"""Updates: found on the feed, refused when changed or signed for another version, and started after the engine stopped.

The key, the feed and the installer are made up here; a checked window only notes that it would start the installer."""

import base64
import hashlib
import json
import os
import shutil
from pathlib import Path

from Crypto.PublicKey import ECC
from Crypto.Signature import eddsa

from .server import Files
from .session import Live

KEY = ECC.generate(curve="Ed25519")
ID = b"mossdl!!"
PROGRAM = b"MZ made up installer" * 50_000


def text(lines: list[str]) -> str:
    return base64.b64encode("\n".join(lines).encode()).decode()


def packet(kind: bytes, data: bytes) -> str:
    return base64.b64encode(kind + ID + data).decode()


def signature(data: bytes, version: str) -> str:
    signer = eddsa.new(KEY, "rfc8032")
    signed = signer.sign(hashlib.blake2b(data, digest_size=64).digest())
    comment = f"timestamp:1\tfile:MossDL_{version}_x64-setup.exe"
    return text(["untrusted comment: x", packet(b"ED", signed), f"trusted comment: {comment}",
                 base64.b64encode(signer.sign(signed + comment.encode())).decode()])


class Handler(Files):
    files = {"/setup.exe": PROGRAM, "/changed.exe": PROGRAM + b"!"}
    read: list[str] = []

    def do_GET(self) -> None:
        self.read.append(self.path)
        super().do_GET()


def check(live: Live) -> None:
    log = live.folder / "opened.txt"
    public = text(["untrusted comment: x", packet(b"Ed", KEY.public_key().export_key(format="raw"))])

    def offer(file: str, signed_as: str = "99.0.0", version: str = "99.0.0") -> None:
        installer = {"signature": signature(PROGRAM, signed_as), "url": f"{live.base}/{file}"}
        Handler.files["/latest.json"] = json.dumps({"version": version, "platforms": {"windows-x86_64": installer}}).encode()

    def settings() -> None:
        live.go("settings")
        live.click("stab-general")
        live.send('scroll id:"settings-scroll-body" 0 -6000')
        live.send("frame 2")

    def refused(why: str) -> None:
        settings()
        live.click("update-now")
        live.wait(f"refused: {why}", lambda: why in live.label("update-text"))

    os.environ["MOSSDL_DRIVER_OPENED"] = str(log)
    os.environ["MOSSDL_DRIVER_UPDATES"] = f"{live.base}/latest.json|{public}"
    offer("setup.exe", version="0.0.1")
    live.ui.close()
    live.open()
    live.ready()
    live.wait("the feed is read at the start", lambda: "/latest.json" in Handler.read, 20)
    assert not live.shown('id:"update-text"'), "an older version is offered"
    offer("changed.exe")
    settings()
    live.click("update-check")
    live.wait("Check now finds a new version", lambda: live.shown('id:"update-now"'))
    live.restart()
    live.ready()
    live.wait("a new version is told by itself", lambda: "99.0.0" in live.label("update-text"), 20)
    live.shot("1_banner")
    live.click("update-later")
    assert not live.shown('id:"update-text"'), "Later does not close it"
    live.restart()
    live.ready()
    live.wait("told again after a restart", lambda: live.shown('id:"update-text"'), 20)
    refused("not signed by MossDL")
    live.shot("2_refused")

    offer("setup.exe", signed_as="1.0.0")
    live.restart()
    live.ready()
    live.wait("the feed is read again", lambda: live.shown('id:"update-text"'), 20)
    refused("not as version 99.0.0")
    assert not log.exists(), log.read_text(encoding="utf-8")

    offer("setup.exe")
    live.restart()
    live.ready()
    live.wait("the feed is read once more", lambda: live.shown('id:"update-text"'), 20)
    live.ui.proc.stdin.write('click id:"update-install"\n')  # It may end before it can reply.
    live.ui.proc.stdin.flush()
    assert live.ui.proc.wait(timeout=30) == 0
    what, path = log.read_text(encoding="utf-8").strip().split(" ", 1)
    assert what == "install" and Path(path).read_bytes() == PROGRAM, (what, path)
    shutil.rmtree(Path(path).parent)
    print("ok  the verified installer is started after MossDL has closed")

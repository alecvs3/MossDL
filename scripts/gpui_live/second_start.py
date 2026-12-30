"""Starting MossDL again hands its links to the window that is open, and the browser extension reaches the app."""

import json
import socket
import struct
import subprocess

from .session import Live


class Extension:
    """Speaks to the app the way the native messaging host does."""

    def __init__(self, live: Live) -> None:
        info = json.loads((live.folder / "browser_bridge.json").read_text(encoding="utf-8"))
        self.socket = socket.create_connection((info["host"], info["port"]), 5)
        self.socket.settimeout(60)
        assert self.ask({"auth": info["token"]}) == {"ok": True}

    def ask(self, message: dict) -> dict:
        raw = json.dumps(message).encode()
        self.socket.sendall(struct.pack("<I", len(raw)) + raw)
        size = struct.unpack("<I", self.read(4))[0]
        return json.loads(self.read(size))

    def read(self, size: int) -> bytes:
        data = b""
        while len(data) < size:
            part = self.socket.recv(size - len(data))
            assert part, "the app closed the connection"
            data += part
        return data


def check(live: Live) -> None:
    def start_again(*links: str) -> None:
        done = subprocess.run([str(live.exe), "--data-dir", str(live.folder), *links], timeout=20, capture_output=True)
        assert done.returncode == 0, done.stderr

    live.ready()
    start_again()
    live.send("frame 2")
    assert not live.shown('id:"add-url-submit"'), "a start without links opened the Add window"
    start_again(f"{live.base}/first.bin")
    live.wait("a second start hands over its link and ends", lambda: live.shown('id:"add-url-submit"'))
    start_again(f"{live.base}/second.bin")
    live.send("wait 500")
    live.checked()
    live.shot("1_links")
    assert live.tasks() == {}, "a link was added without being confirmed"
    live.click("add-url-submit")
    for name in ("first.bin", "second.bin"):
        live.wait(f"{name} downloads after it is confirmed", live.state(name, "completed"), 40)

    extension = Extension(live)
    envelope = {"version": "browser-capture/1", "origin": {"extension_origin": "moz-extension://check", "page_origin": ""}}
    hello = extension.ask({**envelope, "type": "hello", "request_id": "1", "capabilities": []})
    assert hello["type"] == "hello_ack" and hello["state"] == "ready", hello
    print("ok  the browser extension is answered", flush=True)
    status = extension.ask({**envelope, "type": "status", "request_id": "2"})
    assert status["type"] != "error", status
    print("ok  its messages reach the engine", flush=True)
    live.ui.close()
    assert not (live.folder / "browser_bridge.json").exists(), "the address stayed behind after closing"
    live.open()
    live.ready()

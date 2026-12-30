"""A program sends links to the Click'N'Load port: the window opens Explore with them and says so."""

import base64
import os
import socket
import urllib.parse
import urllib.request

from .session import Live


def check(live: Live) -> None:
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    os.environ["MOSSDL_DRIVER_CNL_PORT"] = str(port)
    try:
        live.restart()
    finally:
        del os.environ["MOSSDL_DRIVER_CNL_PORT"]

    def listening() -> bool:
        try:
            socket.create_connection(("127.0.0.1", port), 1).close()
            return True
        except OSError:
            return False

    def sends(path: str, **fields: str) -> None:
        request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", urllib.parse.urlencode(fields).encode())
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=10) as answer:
            assert b"success" in answer.read(), "the links were refused"

    def listed(name: str) -> bool:
        return any(name in (row["label"] or "") for kind in ("treeitem", "row") for row in live.find(f"role:{kind}"))

    live.ready()
    live.go("settings")
    live.click("stab-general")
    if not live.setting("ui_settings", {}).get("general", {}).get("clickNLoad"):
        live.click("sw-clickNLoad")
    live.wait("the port is open", listening)
    live.go("downloads")
    live.ready()

    sends("/flash/add", urls=f"https://files.example.com/plain-one.bin\r\nhttps://files.example.com/plain-two.bin", source="http://page.test/")
    live.wait("the window opens Explore with both links", lambda: listed("plain-one.bin") and listed("plain-two.bin"), 20, settle=True)
    live.wait("and says so", lambda: any("2" in (found["label"] or "") for found in live.find('id:"toast-pill"')))
    live.shot("1_links")

    # Sent again within a minute, it leaves the user where they are.
    live.go("history")
    key = os.urandom(16)
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    text = "https://files.example.com/locked-three.bin".encode()
    lock = Cipher(algorithms.AES(key), modes.CBC(key)).encryptor()
    locked = lock.update(text + b"\0" * (-len(text) % 16)) + lock.finalize()
    sends("/flash/addcrypted2", crypted=base64.b64encode(locked).decode(), jk=f"function f(){{ return '{key.hex()}'; }}")
    live.wait("the encrypted link is stored", lambda: live.rows("SELECT 1 FROM link_grabber WHERE url LIKE '%locked-three.bin'"))
    live.send("wait 1500")
    assert not listed("locked-three.bin"), "the second batch took the user away from History"
    live.go("explore")
    live.wait("and waits in Explore", lambda: listed("locked-three.bin"), settle=True)
    live.shot("2_encrypted")

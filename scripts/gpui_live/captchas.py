"""Captchas: waiting ones are shown, an answer and a skip reach the engine, and both are in the history.
The checks are made up and belong to no download, so no site is asked anything."""

import base64
import struct
import time
import zlib

from .session import Live


def picture(width: int = 180, height: int = 60) -> str:
    rows = b"".join(b"\0" + b"".join(bytes((60, 130 + x // 3, 90 + y)) if (x // 12 + y // 12) % 2 else b"\xf4\xf4\xf0" for x in range(width))
                    for y in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")
    return "data:image/png;base64," + base64.b64encode(png).decode()


def put_waiting(live: Live, names: tuple = (("answered", "first-host"), ("skipped", "second-host")), click: bool = False) -> None:
    from engine import challenge_lifecycle
    from engine.captcha import CaptchaChallenge
    from engine.db import TaskStore

    live.ui.close()
    store = TaskStore(live.folder / "downloads.sqlite3")
    page = f"{live.base}/check"
    for name, host in names:
        waiting = CaptchaChallenge(id=name, provider_id=host, captcha_type="image_text", timeout_seconds=600.0,
                                   params={"image_data": picture(), "page_url": page})
        challenge_lifecycle.advance(waiting, challenge_lifecycle.MANUAL, "no solver could answer it")
        store.save_captcha_challenge(waiting)
        time.sleep(0.05)
    if click:
        waiting = CaptchaChallenge(id="clicked", provider_id="third-host", captcha_type="positional_click", timeout_seconds=600.0,
                                   params={"image_data": picture(), "page_url": page, "instruction": "Click the open circle"})
        challenge_lifecycle.advance(waiting, challenge_lifecycle.MANUAL, "a person has to click")
        store.save_captcha_challenge(waiting)
    store.db.close()
    live.open()


def check(live: Live) -> None:
    wait = live.wait

    def cards() -> int:
        return sum(live.shown(f'id:"captcha-card-{n}"') for n in range(3))

    def status(name: str) -> str:
        return live.rows("SELECT status FROM captcha_challenges WHERE id=?", name)[0]["status"]

    live.ready()
    live.go("captchas")
    live.shot("1_nothing")
    put_waiting(live)
    live.ready()
    live.go("settings")
    live.click("stab-media")  # asks Python, which is running whenever a download meets a captcha
    live.go("captchas")
    live.click("captab-waiting")
    wait("two captchas wait", lambda: cards() == 2)
    live.shot("2_waiting")
    live.send('click id:"captcha-answer" nth=0')
    live.send('type "K7P2"')
    live.send("key enter")
    wait("one is answered", lambda: cards() == 1)
    live.click("captcha-skip-0")
    wait("the other is skipped", lambda: not live.shown('id:"captcha-card-0"'))
    states = {name: status(name) for name in ("answered", "skipped")}
    # Only the site can confirm an answer, and there is none here.
    assert sorted(states.values()) == ["skipped", "verifying"], states
    for tab in ("history", "shortlinks", "solvers"):
        if live.shown(f'id:"captab-{tab}"'):
            live.click(f"captab-{tab}")
            live.send("wait 1200")
            live.shot(f"3_{tab}")

    # The banner on Downloads leads to the captcha.
    put_waiting(live, names=(("banner", "fourth-host"),))
    live.ready()
    live.go("settings")
    live.click("stab-media")
    live.go("downloads")
    wait("the banner is on Downloads", lambda: live.shown('id:"banner-view"'))
    live.shot("5_banner")
    live.click("banner-view")
    wait("View opens the captchas", lambda: live.shown('id:"captab-waiting"'))

    # A picture to click comes up over any page, also while Python sleeps.
    live.go("downloads")
    put_waiting(live, names=(), click=True)
    live.ready()
    live.go("downloads")
    wait("the picture is shown over Downloads", lambda: live.shown('id:"click-check"'))
    live.shot("4_click")
    live.click("click-check-picture")
    wait("the click reaches the engine", lambda: status("clicked") in ("verifying", "solved", "completed"))
    wait("and the window closes", lambda: not live.shown('id:"click-check"'))

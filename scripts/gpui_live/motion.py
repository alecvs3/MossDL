"""Dialogs and messages come and go softly, bars never pass the engine, and nothing moves when it should stand still.

Windows' own setting is not touched: the second half starts the window with an override."""

import os
import time

from .session import Live


def _message_goes_after(live: Live) -> float:
    live.send("key ctrl-shift-c")
    live.send("frame 2")
    started = time.monotonic()
    live.send('click id:"toast-dismiss"')
    while live.shown('id:"toast-pill"'):
        live.send("frame 1")
        assert time.monotonic() - started < 5, "the message stays"
    return time.monotonic() - started


def check(live: Live) -> None:
    live.ready()
    live.copy(f"{live.base}/slow.bin")
    live.send("key ctrl-n")
    live.send("frame 1")
    live.shot("1_arriving")
    live.checked()
    live.shot("2_dialog")
    live.click("add-url-submit")
    live.wait("the download runs", live.state("slow.bin", "downloading"))
    for n in range(3):
        time.sleep(0.5)
        live.send("frame 1")
        live.shot(f"3_bar_{n}")
    live.send("key down")
    soft = _message_goes_after(live)
    os.environ["MOSSDL_REDUCE_MOTION"] = "1"
    try:
        live.restart()
    finally:
        del os.environ["MOSSDL_REDUCE_MOTION"]
    live.wait("the download is back", lambda: live.shown(f'id:"row-{live.tasks()["slow.bin"]["id"]}"'))
    live.send("key down")
    still = _message_goes_after(live)
    print(f"a message fades for {soft:.2f} s, and without motion {still:.2f} s")
    assert soft > 0.2 > still
    live.shot("4_still")

"""Captcha solvers: a key is saved and its balance asked, a FlareSolverr address is saved and probed (this computer
plays FlareSolverr), a new captcha opens the browser by itself when set, and Solve automatically reaches the engine."""

import json
import os
import time

from .server import Files
from .session import Live


class Handler(Files):
    probed: list[str] = []
    pages = {"/check": "<!doctype html><title>check</title><p>nothing to solve</p>"}

    def reply(self, body: bool) -> None:
        if self.path == "/health":
            self.probed.append(self.path)
            return self.send(b'{"status": "ok"}', "application/json", body)
        super().reply(body)


def put_turnstile(live: Live) -> None:
    from engine import challenge_lifecycle
    from engine.captcha import CaptchaChallenge
    from engine.db import TaskStore

    live.ui.close()
    store = TaskStore(live.folder / "downloads.sqlite3")
    waiting = CaptchaChallenge(id="by-itself", provider_id="some-host", captcha_type="turnstile", timeout_seconds=600.0,
                               params={"page_url": f"{live.base}/check", "sitekey": "1x00000000000000000000AA"})
    challenge_lifecycle.advance(waiting, challenge_lifecycle.MANUAL, "no solver could answer it")
    store.save_captcha_challenge(waiting)
    store.db.close()
    live.open()


def check(live: Live) -> None:
    wait = live.wait
    log = live.folder / "opened.txt"
    os.environ["MOSSDL_DRIVER_OPENED"] = str(log)
    live.restart()

    def config() -> dict:
        found = live.setting("captcha_config", {})
        return {solver["id"]: solver for solver in found.get("solvers", [])}

    def solvers_tab() -> None:
        live.go("settings")
        live.click("stab-media")  # asks Python, which answers for the solvers
        live.go("captchas")
        live.click("captab-solvers")
        wait("the solvers are listed", lambda: live.shown('id:"solver-use-twocaptcha"'))

    live.ready()
    solvers_tab()
    live.shot("1_solvers")

    # A key: saved, shown masked, and its balance asked. The guard refuses the service itself.
    save = live.find('id:"solver-save-twocaptcha"')[0]["bounds"]
    live.send(f'click 400 {save["y"] + save["height"] / 2:.0f}')  # its box, left of its Save button
    live.send('type "0123456789abcdef"')
    live.send("frame 2")
    live.click("solver-save-twocaptcha")
    wait("the key is saved", lambda: config().get("twocaptcha", {}).get("has_key"), settle=True)
    assert "0123456789abcdef" not in json.dumps(live.rows("SELECT * FROM settings")), "the key is in the database"
    live.click("solver-balance-twocaptcha")
    live.send("wait 3000")
    live.shot("2_balance")
    on = config()["twocaptcha"]["enabled"]
    live.click("solver-use-twocaptcha")
    wait("its switch is saved", lambda: config()["twocaptcha"]["enabled"] is not on)

    # FlareSolverr: the address is saved and the engine probes it.
    def address(text: str) -> None:
        live.send("scroll 600 500 0 -4000")
        live.send("frame 2")
        live.fill("flare-box", text)
        live.click("flare-save")
        wait(f"the address {text} is saved", lambda: live.setting("flaresolverr_endpoint") == text, settle=True)
        live.send("scroll 600 500 0 -4000")

    address("http://127.0.0.1:9")
    live.shot("3_flare_off")
    address(live.base)
    live.shot("4_flare_on")

    # Both are still there after a restart, and the probe reaches the stand-in.
    Handler.probed.clear()
    live.restart()
    live.ready()
    solvers_tab()
    wait("the saved address is probed", lambda: Handler.probed, settle=True)
    live.send("scroll 600 500 0 -4000")
    live.shot("5_after_restart")
    live.send("scroll 600 500 0 4000")
    live.shot("6_key_after_restart")

    # A new captcha opens the browser by itself once the switch is on.
    live.click("captab-waiting")
    if not live.setting("ui_settings", {}).get("captcha", {}).get("captchaAutoOpenManual"):
        live.click("cap-open-browser")
    wait("the switch is on", lambda: live.setting("ui_settings")["captcha"].get("captchaAutoOpenManual") is True)
    log.unlink(missing_ok=True)
    put_turnstile(live)
    live.ready()
    live.go("settings")
    live.click("stab-media")  # a captcha from before a restart shows once Python runs, as it does when a new one arrives
    opened = lambda: log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    wait("the browser is opened by itself", lambda: opened())
    live.send("wait 4000")
    assert opened() == [f"browse {live.base}/check"], opened()
    print("ok  opened once, at the captcha's page", flush=True)

    # Solve automatically reaches the engine, which runs its own solver on the local page.
    live.go("settings")
    live.click("stab-media")
    live.go("captchas")
    live.click("captab-waiting")
    wait("the captcha waits", lambda: live.shown('id:"captcha-auto-0"'))
    row = lambda: live.rows("SELECT * FROM captcha_challenges WHERE id='by-itself'")[0]
    before = row()
    live.click("captcha-auto-0")
    started = time.monotonic()
    after = wait("the engine takes it up", lambda: (now := row()) != before and now, 45)
    changed = {key: after[key] for key in after if after[key] != before[key] and key != "params_json"}
    print(f"after {time.monotonic() - started:.1f} s: {changed}", flush=True)
    live.send("wait 1700")
    live.shot("7_auto")


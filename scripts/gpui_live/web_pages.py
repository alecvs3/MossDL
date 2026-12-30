"""Every button that opens a web page names the right one. The checked window notes the address instead of opening it.
Also: a captcha is handed to the browser, and the short link page answers. Only known shorteners are followed, so
the local address used here is already its own end."""

import os

from .session import Live


def check(live: Live) -> None:
    from engine import challenge_lifecycle
    from engine.captcha import CaptchaChallenge
    from engine.db import TaskStore

    log = live.folder / "opened.txt"
    os.environ["MOSSDL_DRIVER_OPENED"] = str(log)
    live.ui.close()
    store = TaskStore(live.folder / "downloads.sqlite3")
    waiting = CaptchaChallenge(id="browser", provider_id="some-host", captcha_type="turnstile", timeout_seconds=600.0,
                               params={"page_url": f"{live.base}/check", "sitekey": "1x00000000000000000000AA"})
    challenge_lifecycle.advance(waiting, challenge_lifecycle.MANUAL, "no solver could answer it")
    store.save_captcha_challenge(waiting)
    store.db.close()
    live.open()
    wait, click = live.wait, live.click

    def opened(part: str, step: str) -> None:
        wait(step, lambda: log.exists() and any(line.startswith("browse ") and part in line for line in log.read_text(encoding="utf-8").splitlines()))
        print("   ", log.read_text(encoding="utf-8").strip())
        log.unlink()

    live.ready()
    for entry, part in (("documentation", "http"), ("report-bug", "issues"), ("whats-new", "http")):
        click("menu-help")
        click(f"mi-help-{entry}")
        opened(part, f"Help > {entry}")
    live.go("settings")
    live.send('scroll id:"settings-scroll-body" 0 -4000')
    live.send("wait 500")
    for button, part in (("ext-chrome", "chromewebstore.google.com"), ("ext-firefox", "addons.mozilla.org")):
        click(button)
        opened(part, button)
    click("stab-plugins")
    wait("the plugins are listed", lambda: live.shown('id:"plugin-search"'))
    click("plugin-search")
    live.send('type "zzz"')
    live.send("wait 300")
    click("plugin-request")
    opened("github.com", "a new site is asked for")

    live.go("downloads")
    live.add("page.bin")
    wait("it completes", live.state("page.bin", "completed"), settle=True)
    click(f'row-{live.tasks()["page.bin"]["id"]}', "right")
    if live.shown('id:"ctx-browser"'):
        click("ctx-browser")
        opened("127.0.0.1", "the source page of a download")

    live.go("settings")
    click("stab-media")  # asks Python, which is running whenever a download meets a captcha
    live.go("captchas")
    click("captab-waiting")
    wait("the captcha waits", lambda: live.shown('id:"captcha-card-0"'))
    live.shot("1_captcha")
    click("captcha-browser-0")
    opened("127.0.0.1", "the captcha is handed to the browser")

    click("captab-shortlinks")
    live.fill("shortlink-box", f"{live.base}/go")
    click("shortlink-go")
    wait("the short link page answers", lambda: live.shown('id:"shortlink-copy"'), 40)
    live.shot("2_shortlink")
    click("shortlink-copy")
    wait("its end is copied", lambda: live.clipboard.exists() and live.clipboard.read_text(encoding="utf-8").endswith("/go"))

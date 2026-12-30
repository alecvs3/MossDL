"""Settings that other checks leave out: shared browser logins, saved archive passwords, Click'N'Load status and retry,
the notification sound, the FlareSolverr address, the Google sign-in page, the ad lists, the accent colour, and the
button that leads from a failed download to the setting it needs. Nothing is opened or fetched outside this computer."""

import os
import socket

from PIL import Image
from verify_gpui_ui import OUT_DIR

from .session import Live

RED = (232, 17, 35)


def holding_cnl_port() -> socket.socket | None:
    """Takes Click'N'Load's port while the check's engine starts, unless another program has it already."""
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        holder.bind(("127.0.0.1", 9666))
    except OSError:
        holder.close()
        return None
    holder.listen()
    return holder


def red_pixels(name: str) -> int:
    picture = Image.open(OUT_DIR / name).convert("RGB")
    return sum(count for count, colour in picture.getcolors(picture.width * picture.height)
               if sum(abs(a - b) for a, b in zip(colour, RED)) < 12)


def check(live: Live) -> None:
    wait, click, shown = live.wait, live.click, live.shown
    log = live.folder / "opened.txt"
    os.environ["MOSSDL_DRIVER_OPENED"] = str(log)

    def tab(name: str) -> None:
        live.go("settings")
        click(f"stab-{name}")

    def saved(section: str, key: str) -> object:
        return live.setting("ui_settings", {}).get(section, {}).get(key)

    def into_view(id: str) -> None:
        live.send("scroll 600 500 0 6000")
        for _ in range(30):
            live.send("frame 2")
            found = live.find(f'id:"{id}"')
            if found and found[0]["visible"]:
                return
            live.send("scroll 600 500 0 -150")
        raise AssertionError(f"{id} is not on the page")

    live.ready()
    live.add("gone.bin")
    wait("a dead link fails", live.state("gone.bin", "failed"), 45)

    # What only the engine writes is seeded while the window is closed.
    live.ui.close()
    from engine.db import TaskStore

    store = TaskStore(live.folder / "downloads.sqlite3")
    store.set_setting("browser_shared_sessions", {"example.test": {"domain": "example.test", "cookie_count": 3, "updated_at": 1}})
    store.set_setting("site_password_origins", {"https://files.example.test": {"ref": "keychain://made-up", "updated_at": 1}})
    failed = next(task for task in store.list() if task.source_url.endswith("gone.bin"))
    failed.stage_detail = {**(failed.stage_detail or {}), "failure_code": "ffmpeg"}
    store.save(failed)
    store.db.close()
    holder = holding_cnl_port()
    live.open()
    live.ready()

    # A failed download leads to the setting it needs.
    click(f"row-{failed.id}", "right")
    click("ctx-details")
    wait("the details offer the fix", lambda: shown('id:"sheet-fix"'))
    click("sheet-fix")
    wait("Settings opens at that setting", lambda: shown('id:"settings-wanted"'))
    live.shot("1_wanted")

    # Click'N'Load: the port is taken, then free again.
    tab("general")
    if not saved("general", "clickNLoad"):
        click("sw-clickNLoad")
    wait("a taken port offers Retry", lambda: shown('id:"cnl-retry"'))
    live.shot("2_cnl_taken")
    if holder:
        holder.close()
        click("cnl-retry")
        wait("Retry takes the port", lambda: not shown('id:"cnl-retry"'), settle=True)
        with socket.create_connection(("127.0.0.1", 9666), timeout=3):
            print("ok  Click'N'Load listens again", flush=True)
        live.shot("3_cnl_listening")
    else:
        print("skipped: port 9666 belongs to another program, so Retry cannot succeed", flush=True)

    # Shared browser logins: listed and cleared.
    wait("the shared login is listed", lambda: shown('id:"clear-login-0"'))
    into_view("clear-login-0")
    live.shot("4_logins")
    click("clear-login-0")
    wait("it is cleared", lambda: live.setting("browser_shared_sessions") == {}, settle=True)
    assert not shown('id:"clear-login-0"'), "the cleared login is still listed"

    tab("notifications")
    click("sel-soundPreset")
    click("opt-chime")
    wait("the sound is saved", lambda: saved("notifications", "soundPreset") == "chime")

    tab("captcha")
    if not saved("captcha", "captchaFlare"):
        into_view("sw-captchaFlare")
        click("sw-captchaFlare")
    into_view("captchaFlareEndpoint")
    live.fill("captchaFlareEndpoint", live.base)
    live.send("key enter")
    wait("the engine takes the FlareSolverr address", lambda: live.setting("flaresolverr_endpoint") == live.base)

    # Accounts: forget a password, and the Google sign-in page.
    tab("accounts")
    wait("the saved password's site is listed", lambda: shown('id:"password-forget-0"'))
    live.shot("5_passwords")
    click("password-forget-0")
    wait("it is forgotten", lambda: live.setting("site_password_origins") == {}, settle=True)
    assert not shown('id:"password-forget-0"'), "the forgotten password is still listed"
    click("account-add")
    wait("the form offers Google", lambda: shown('id:"google-signin"'))
    click("google-signin")
    wait("its address is opened", lambda: log.exists() and "browse https://accounts.google.com/o/oauth2/v2/auth?" in log.read_text(encoding="utf-8"))

    # Ad lists: their state, and an update that cannot reach anything here.
    tab("network")
    into_view("adblock-update")
    wait("the ad lists' state is shown", lambda: shown('id:"adblock-update"'), settle=True)
    live.shot("6_adblock")
    # Update is for the full lists; the guard refuses every one of their sites.
    into_view("sw-adblockFullLists")
    click("sw-adblockFullLists")
    wait("full lists are on", lambda: saved("network", "adblockFullLists") is True)
    into_view("adblock-update")
    live.send("wait 3000")
    click("adblock-update")
    wait("the update says how it went", lambda: shown('id:"toast-pill"'), 30)
    print("   ", live.label("toast-pill"), flush=True)
    live.shot("7_adblock_updated")

    # The accent colour: chosen, seen, kept, and replaced by a theme's own.
    tab("appearance")
    live.shot("8_accent_before")
    before = red_pixels("live_settings_more_8_accent_before.png")

    into_view("accent-red")
    click("accent-red")
    wait("red is saved", lambda: str(saved("appearance", "colorAccent")).upper() == "#E81123")
    live.restart()
    live.ready()
    tab("appearance")
    into_view("accent-red")
    assert live.find('id:"accent-red"')[0]["checked"], "red is not chosen after a restart"
    live.shot("9_accent_red")
    assert red_pixels("live_settings_more_9_accent_red.png") > before + 100, "nothing turned red"
    live.send('scroll id:"settings-scroll-body" 0 6000')
    live.send("frame 2")
    click("theme-card-evergreen")
    wait("the theme brings its own accent", lambda: str(saved("appearance", "colorAccent")).lower() == "#2f9e68")

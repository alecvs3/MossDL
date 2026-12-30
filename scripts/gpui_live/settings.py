"""Settings: what is saved, and that the engine acts on it. Nothing here touches Windows itself: starting with
Windows, the browser extension and the clipboard watcher are left alone."""

import io
import json
import time
import zipfile

from .server import BODY, Files
from .session import Live

INSIDE = b"moss\n" * 100


def plain_zip() -> bytes:
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as archive:
        archive.writestr("inside.txt", INSIDE)
    return packed.getvalue()


class Handler(Files):
    files = {"/plain.zip": plain_zip()}


def check(live: Live) -> None:
    wait = live.wait

    def saved(section: str, key: str) -> object:
        return live.setting("ui_settings", {}).get(section, {}).get(key)

    def becomes(section: str, key: str, value: object) -> None:
        wait(f"{key} is saved", lambda: saved(section, key) == value)

    def find(words: str) -> None:
        live.go("settings")
        live.send("key ctrl-f")
        live.send("key ctrl-a")
        live.send(f"type {json.dumps(words)}")
        live.send("frame 2")

    def put(key: str, text: str) -> None:
        live.fill(key, text)
        live.send("key enter")

    def choose(key: str, value: str) -> None:
        live.click(f"sel-{key}")
        live.click(f"opt-{value}")

    live.ready()

    # A speed limit holds: 6 MB at 2 MB/s.
    live.go("settings")
    live.click("stab-network")
    live.click("sw-speedLimit")
    becomes("network", "speedLimit", True)
    put("speedLimitVal", "2")
    becomes("network", "speedLimitVal", 2)
    live.shot("1_network")
    live.go("downloads")
    live.add("capped.bin")
    started = time.monotonic()
    wait("a capped download completes", live.state("capped.bin", "completed"))
    took = time.monotonic() - started
    assert took > len(BODY) / 2**20 / 2 * 0.6, f"6 MB at 2 MB/s took only {took:.1f} s"
    find("limit download speed")
    live.click("sw-speedLimit")
    becomes("network", "speedLimit", False)

    # A proxy needs a usable address.
    find("proxy")
    live.click("sw-proxy")
    put("proxyAddr", "nonsense")
    live.send("wait 500")
    assert not saved("network", "proxy"), "a proxy without an address was turned on"
    put("proxyAddr", live.base.removeprefix("http://"))
    becomes("network", "proxy", True)
    live.click("sw-proxy")
    becomes("network", "proxy", False)

    # Archives are unpacked into the chosen folder.
    unpacked = live.folder / "unpacked here"
    unpacked.mkdir()
    find("extract")
    put("extractPath", str(unpacked))
    becomes("general", "extractPath", str(unpacked))
    live.click("sw-autoExtractArchives")
    becomes("general", "autoExtractArchives", True)
    live.go("downloads")
    live.add("plain.zip")
    wait("an archive is unpacked there", lambda: any(file.read_bytes() == INSIDE for file in unpacked.rglob("inside.txt")), 45)

    # Media defaults.
    live.go("settings")
    live.click("stab-media")
    choose("mediaMaxResolution", "720")
    becomes("media", "mediaMaxResolution", "720")
    choose("mediaMode", "audio_only")
    becomes("media", "mediaMode", "audio_only")
    find("cookies")
    choose("mediaCookiesBrowser", "firefox")
    becomes("media", "mediaCookiesBrowser", "firefox")
    choose("mediaCookiesBrowser", "")
    becomes("media", "mediaCookiesBrowser", "")

    # Export, change something, and import it back.
    live.click("stab-general")
    export = live.find('id:"set-export"')
    assert export, "no export button"
    live.send('scroll id:"settings-scroll-body" 0 -4000')
    live.send("frame 2")
    live.click("set-export")
    text = wait("settings are copied", lambda: live.clipboard.exists() and '"mediaMaxResolution"' in (t := live.clipboard.read_text(encoding="utf-8")) and t)
    live.copy(text.replace('"720"', '"480"'))
    live.click("set-import")
    wait("the import shows what would change", lambda: live.shown('id:"set-apply"'))
    live.send('scroll id:"settings-scroll-body" 0 -4000')
    live.shot("2_import")
    live.click("set-apply")
    becomes("media", "mediaMaxResolution", "480")

    # Entries whose files are gone. An archive that was deleted after unpacking counts as gone too.
    live.copy("")  # The Add window offers the links of what was copied, and the settings hold one.
    live.go("downloads")
    live.add("kept.bin")
    wait("another completes", live.state("kept.bin", "completed"))
    live.go("settings")
    next(live.folder.rglob("capped.bin")).unlink()
    live.send('scroll id:"settings-scroll-body" 0 -4000')
    live.click("set-scan")
    wait("the missing file is found", lambda: live.shown('id:"set-remove-missing"'))
    live.click("set-remove-missing")
    wait("its entry is removed", lambda: set(live.tasks()) == {"kept.bin"})

    # Shortcuts: rebind, see a clash, persist across restart, and reset.
    live.click("stab-shortcuts")
    live.click("sc-change-pause-all")
    live.send("key ctrl-a")
    wait("clashing shortcut is saved", lambda: saved("general", "hotkeys") == '{"pause-all":["ctrl+a"]}')
    wait("conflict banner shows", lambda: live.shown('id:"sc-conflict-banner"'))
    live.shot("3_shortcuts_conflict")
    live.click("sc-change-pause-all")
    live.send("key ctrl-shift-z")
    wait("rebound shortcut is saved", lambda: saved("general", "hotkeys") == '{"pause-all":["ctrl+shift+z"]}')

    # All of it is still there after a restart, and every tab opens.
    live.restart()
    live.ready()
    live.go("settings")
    assert saved("general", "hotkeys") == '{"pause-all":["ctrl+shift+z"]}'
    live.click("stab-shortcuts")
    wait("reset all is shown after restart", lambda: live.shown('id:"sc-reset-all"'))
    live.click("sc-reset-all")
    becomes("general", "hotkeys", "")
    for size, look in (((1280, 820), "dark"), ((900, 600), "light")):
        live.send("resize %d %d" % size)
        for tab in ("general", "media", "network", "appearance", "notifications", "captcha", "shortcuts", "routes", "accounts", "plugins"):
            live.send('scroll id:"stab-shortcuts" 0 -2000' if tab in ("accounts", "plugins") else 'scroll id:"stab-shortcuts" 0 2000')
            live.send("wait 200")
            live.click(f"stab-{tab}")
            live.send("wait 250")
            live.shot(f"tab_{look}_{tab}")
        if look == "dark":
            live.send('scroll id:"stab-shortcuts" 0 2000')
            live.send("wait 200")
            live.click("stab-appearance")
            choose("colorMode", "light")
            becomes("appearance", "colorMode", "light")
    assert saved("media", "mediaMaxResolution") == "480"

"""The window of the first start: every step reads the real engine, and the choices are saved."""

import os

from .session import Live


def check(live: Live) -> None:
    live.wait("the window opens on a new profile", lambda: live.shown('id:"setup-wizard"'))
    chosen = live.folder / "chosen folder"
    chosen.mkdir()
    answer = live.folder / "picked.txt"
    answer.write_text(str(chosen), encoding="utf-8")
    os.environ["MOSSDL_DRIVER_FOLDER"] = str(answer)
    live.ui.close()
    live.open()
    live.wait("it opens again until it is finished", lambda: live.shown('id:"setup-wizard"'))
    live.click("wiz-folder")
    live.wait("the folder is saved", lambda: (live.setting("ui_settings") or {}).get("general", {}).get("savePath") == str(chosen))
    live.shot("1_general")
    live.click("wiz-next")
    live.wait("the browsers' state is known", lambda: live.shown('id:"clearcote-install"') or "Installed" in live.label("clearcote"))
    live.shot("2_browsers")
    live.click("wiz-next")
    live.wait("the video tools are known", lambda: live.shown('id:"extractors-update"') and live.shown('id:"rar-check"'), 60)
    live.send("wait 1500")
    live.shot("3_tools")
    live.click("wiz-next")
    live.click("theme-card-evergreen")
    live.click("sel-language")
    live.shot("4_language")
    live.click("opt-de")
    live.wait("the language changes at once", lambda: live.label("wiz-next") == "Weiter")
    live.shot("5_appearance")
    live.click("wiz-next")
    live.shot("6_extension")
    assert not live.setting("ui_settings").get("captcha", {}).get("captchaMaster"), "solving is on before the end"
    live.click("wiz-finish")

    def saved() -> bool:
        settings = live.setting("ui_settings")
        captcha = settings.get("captcha", {})
        return bool(settings["general"].get("onboardingCompleted") and all(captcha.get(k) for k in ("captchaAcknowledged", "captchaMaster", "captchaAutoSolve")))

    live.wait("finishing saves the agreement", saved)
    live.restart()
    live.wait("the window does not come back", lambda: live.shown('id:"nav-downloads"'))
    live.send("wait 1500")
    assert not live.shown('id:"setup-wizard"')

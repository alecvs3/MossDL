"""A download through the custom proxy from Settings. The site's name exists nowhere, so only the proxy can reach it."""

from .server import BODY, Files
from .session import Live

SITE = "http://moss-files.test"


class Handler(Files):
    through: list[str] = []

    def reply(self, body: bool) -> None:
        if self.path.startswith(SITE):
            Handler.through.append(self.path)
            self.path = self.path.removeprefix(SITE)
        super().reply(body)


def check(live: Live) -> None:
    live.ready()
    live.go("settings")
    live.click("stab-network")
    live.click("sw-proxy")
    live.fill("proxyAddr", live.base.removeprefix("http://"))
    live.send("key enter")
    live.wait("the proxy is on", lambda: live.setting("ui_settings", {}).get("network", {}).get("proxy") is True)
    live.shot("1_settings")
    live.go("downloads")
    live.copy(f"{SITE}/behind.bin")
    live.send("key ctrl-shift-v")
    live.wait("it is added", lambda: "behind.bin" in live.tasks())
    live.wait("it completes", live.state("behind.bin", "completed"), 45, settle=True)
    assert Handler.through, "nothing went through the proxy"
    assert next(live.folder.rglob("behind.bin")).read_bytes() == BODY
    print("ok  the whole file came through the proxy")

"""The guided tour: its sample set really downloads, Explore reads the sample page, and nothing of it stays."""

from .session import Live


def check(live: Live) -> None:
    wait, send, click = live.wait, live.send, live.click

    def samples() -> list[dict]:
        return live.rows("SELECT * FROM tasks WHERE source_url LIKE '%MossDL-Showcase-Pack%'")

    live.ready()
    click("menu-help")
    click("mi-help-tutorial")
    send("wait 400")
    live.shot("1_welcome")
    click("tour-next")
    wait("the sample set downloads", lambda: len(samples()) >= 3 and any(row["state"] in ("downloading", "completed") for row in samples()), 30)
    folder = samples()[0]["destination"]
    send("wait 600")
    live.shot("2_samples")
    click("tour-next")
    send("wait 400")
    live.shot("3_toolbar")
    click("tour-next")
    wait("Explore lists the sample page", lambda: any("Showcase" in (r["label"] or "") for r in live.find("role:treeitem")), 45)
    send("wait 600")
    live.shot("4_explore")
    click("tour-next")
    send("wait 400")
    live.shot("5_finish")
    click("tour-advanced")
    send("wait 600")
    live.shot("6_routes")
    wait("the samples are gone", lambda: not samples() and not live.rows("SELECT 1 FROM download_history"))
    from pathlib import Path

    wait("and their files", lambda: not Path(folder).exists() or not any(Path(folder).iterdir()))
    for _ in range(3):
        click("tour-next")
    send("wait 300")
    assert not live.shown('id:"tour-card"'), "the tour stays open"
    wait("it is noted as done", lambda: live.setting("ui_settings", {}).get("general", {}).get("tutorialCompleted") is True)
    live.go("explore")
    send("wait 400")
    live.shot("7_after")

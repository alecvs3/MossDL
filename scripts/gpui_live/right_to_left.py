"""Arabic: texts, dates and text boxes. The layout itself is not mirrored; the pictures show what a reader gets."""

from .session import Live


def check(live: Live) -> None:
    from engine.db import TaskStore

    live.ready()
    live.add("small.bin")
    live.wait("a download completes", live.state("small.bin", "completed"), settle=True)
    live.ui.close()
    store = TaskStore(live.folder / "downloads.sqlite3")
    settings = store.get_setting("ui_settings", {})
    settings.setdefault("appearance", {})["language"] = "ar"
    store.set_setting("ui_settings", settings)
    store.db.close()
    live.open()
    live.ready()
    live.send("frame 3")
    live.shot("1_list")
    live.send("key down")
    live.click(f'row-{live.tasks()["small.bin"]["id"]}', "right")
    live.shot("2_menu")
    live.send("key escape")
    live.send("key ctrl-n")
    live.send("frame 2")
    live.send('type "https://example.test/ملف.zip"')
    live.send("frame 2")
    live.shot("3_dialog")
    live.send("key escape")
    live.go("settings")
    live.shot("4_settings")

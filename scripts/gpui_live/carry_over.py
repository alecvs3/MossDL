"""The first start takes the settings of another MossDL folder along, leaves its downloads there, and changes nothing in it."""

import hashlib
import sys
import tempfile
from pathlib import Path

from verify_gpui_ui import REPO_ROOT, GpuiDriverSession

from .session import Live, prepare


def check(live: Live) -> None:
    def state(folder: Path) -> dict[str, str]:
        return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in folder.iterdir() if path.is_file()}

    live.ready()
    live.ui.close()
    with tempfile.TemporaryDirectory(prefix="mossdl-live-other-", ignore_cleanup_errors=True) as name:
        other = Path(name)
        prepare(other, live.base, True)
        sys.path.insert(0, str(REPO_ROOT))
        from engine.db import TaskStore

        store = TaskStore(other / "downloads.sqlite3")
        settings = store.get_setting("ui_settings")
        settings["appearance"] = {"themeName": "daylight"}
        store.set_setting("ui_settings", settings)
        store.save_route_profile({"id": "mine", "kind": "http_proxy", "endpoint": "http://127.0.0.1:9", "enabled": True, "healthcheck_url": f"{live.base}/ip"})
        store.db.execute("INSERT INTO tasks(id,source_url,destination,state,backend) VALUES ('t','http://127.0.0.1/a.bin','x','paused','rust')")
        store.db.commit()
        store.db.close()
        before = state(other)

        for path in live.folder.glob("downloads.sqlite3*"):
            path.unlink()
        live.ui = GpuiDriverSession(live.exe, data_dir=live.folder, extra=["--carry-from", name])
        live.send = live.ui.send
        live.wait("it is told", lambda: live.label("toast-pill").startswith("Your settings, connections and accounts"))
        live.send("frame 3")
        live.shot("1_told")
        assert not live.shown('id:"setup-wizard"'), "the first-run window came although everything was set up"
        assert live.setting("ui_settings")["appearance"]["themeName"] == "daylight"
        assert live.rows("SELECT endpoint FROM route_profiles WHERE id='mine'"), "the connection is missing"
        assert live.tasks() == {}, "downloads came along"
        assert state(other) == before, "the other folder was changed"
        print("ok  settings and connections came along; the other folder is untouched", flush=True)

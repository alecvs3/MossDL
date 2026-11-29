"""Private JDownloader 2 copy for the benchmark, its cfg policy, and the local API client.

JD keeps all state (cfg, download list, lock file) inside its install folder, so the
benchmark runs a *copy* of the operator's install: their own JD, download list,
accounts and settings are never touched, and it can even keep running (Click'n'Load
and My.JDownloader are switched off in the copy so the two never collide).

The copy keeps the operator's UI state (dismissed dialogs, first-run flags) so no
first-start wizard appears, but every file that affects transfers is *replaced* by
the minimal dict below: a key JD does not find takes its factory default
(GeneralSettings.java etc.), so "defaults" really means factory defaults.
"""

from __future__ import annotations

import json
import shutil
import urllib.parse
import urllib.request
from pathlib import Path

GENERAL = "org.jdownloader.settings.GeneralSettings"
LINKGRABBER = "org.jdownloader.gui.views.linkgrabber.addlinksdialog.LinkgrabberSettings"

# Whole files written from scratch (everything else in them = factory default).
REPLACE = {
    GENERAL + ".json": {
        "iffileexistsaction": "OVERWRITE_FILE",          # harness deletes dest anyway; never ask
        "autostartdownloadoption": "NEVER",               # resume scenario starts explicitly
        "showcountdownonautostartdownloads": False,
        "autoopencontainerafterdownload": False,
        "cleanupafterdownloadaction": "NEVER",            # the adapter removes links itself
        "dupemanagerenabled": False,                      # same URLs every trial: no dupe prompts
        "closedwithrunningdownloads": False,
    },
    LINKGRABBER + ".json": {
        # API "autostart" confirms after AutoConfirmDelay (factory 15000 ms): a UI grace period
        # for clipboard adds, not a transfer setting, so it is zeroed for every policy.
        "autoconfirmdelay": 0,
        "autoextractionenabled": False, "linkgrabberautoconfirmenabled": False,
        "autofilladdlinksdialogwithclipboardcontentenabled": False,
    },
    "jd.controlling.linkcollector.LinkCollectorConfig.json": {"dupemanagerenabled": False},
}
# Keys merged into the copied file (UI noise only; no effect on transfers).
MERGE = {
    "org.jdownloader.api.RemoteAPIConfig.json": {   # Deprecated API on 127.0.0.1:3128, no Click'n'Load
        "deprecatedapienabled": True, "externinterfaceenabled": False, "externinterfacelocalhostonly": True},
    "org.jdownloader.api.myjdownloader.MyJDownloaderSettings.json": {"autoconnectenabledv2": False},
    "org.jdownloader.extensions.extraction.ExtractionExtension.json": {"enabled": False},
    "org.jdownloader.settings.SilentModeSettings.json": {"manualenabled": True, "autoresetonstartupenabled": False},
    "org.jdownloader.gui.notify.gui.BubbleNotifyConfig.json": {"bubblenotifyenabledstate": "NEVER"},
    "org.jdownloader.updatev2.UpdateSettings.json": {"autoupdatecheckenabled": False,
                                                     "installupdatesonexitenabled": False},
    "org.jdownloader.gui.jdtrayicon.TrayExtension.json": {"startminimizedenabled": True, "onminimizeaction": "TO_TRAY"},
    "org.jdownloader.settings.GraphicalUserInterfaceSettings.json": {
        "clipboardmonitored": False, "specialdealoboomdialogvisibleonstartup": False, "helpdialogsenabled": False,
        "balloonnotificationenabled": False, "bannerenabled": False},
    "org.jdownloader.settings.SoundSettings.json": {"captchasoundenabled": False},
}
# Operator state that must not leak into the copy.
IGNORE = shutil.ignore_patterns("downloadList*.zip", "linkcollector*.zip", "*.ejs", "ProxySelector*",
                                "*customproxylist*", "logs", "tmp", "JD2.lock", "JDownloader.pid")


def build(home: Path, sandbox: Path) -> None:
    """Create the copy once, then (re)apply cfg on every launch.

    The copy is never re-made because its build differs from the operator's: JD's
    updater upgrades the copy on its own, so a re-copy would downgrade it and make JD
    download and install the same update again (and exit, see ``jdownloader._launch``)
    on every run. Delete the folder to re-copy."""
    if not (sandbox / "JDownloader.jar").is_file():
        if sandbox.exists():
            shutil.rmtree(sandbox)
        shutil.copytree(home, sandbox, ignore=IGNORE)
    cfg = sandbox / "cfg"
    for name in ("downloadList", "linkcollector"):  # start every run with empty lists
        for old in cfg.glob(name + "*.zip"):
            old.unlink()
    for name, keys in REPLACE.items():
        (cfg / name).write_text(json.dumps(keys), encoding="utf-8")
    for name, keys in MERGE.items():
        path = cfg / name
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        data.update(keys)
        path.write_text(json.dumps(data), encoding="utf-8")


def java_argv(sandbox: Path) -> list[str]:
    """javaw (no console window) straight on the jar: the install4j launcher adds nothing we need.
    -Djava.awt.headless=true was tried on r50639: the JVM exits 0 at once without a log."""
    return [str(sandbox / "jre" / "bin" / "javaw.exe"), "-jar", str(sandbox / "JDownloader.jar"), "-norestart"]


class Api:
    """Deprecated local API: ``/namespace/method?arg1&arg2``, each arg URL-encoded JSON."""

    def __init__(self, base: str) -> None:
        self.base = base

    def __call__(self, path: str, *args, timeout: float = 10):
        query = "&".join(urllib.parse.quote(json.dumps(arg)) for arg in args)
        with urllib.request.urlopen(self.base + path + ("?" + query if args else ""), timeout=timeout) as resp:
            body = json.loads(resp.read() or b"null")
        return body.get("data") if isinstance(body, dict) else body

    def set(self, key: str, value) -> None:
        if not self("/config/set", GENERAL, None, key, value):
            raise RuntimeError(f"JD refused config/set {key}={value}")

    def get(self, key: str, interface: str = GENERAL):
        return self("/config/get", interface, None, key)

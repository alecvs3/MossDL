"""Stands in for GitHub, nodejs.org and the sites of the filter lists. The browsers it hands out cannot run."""
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
import zipfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

CALLS = {"clearcote_status", "clearcote_install", "clearcote_uninstall", "camoufox_status", "camoufox_install", "camoufox_uninstall", "node_driver_status",
         "stealth_sandbox_enter", "stealth_sandbox_exit", "stealth_sandbox_status", "adblock_update", "adblock_status", "clearcote_install_progress",
         "camoufox_install_progress", "stealth_browsers_install_progress"}
HOSTS = {"api.github.com", "github.com", "easylist.to", "ublockorigin.github.io", "pgl.yoyo.org", "nodejs.org"}


def zipped(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for at, (name, text) in enumerate(files.items()):
            archive.writestr(name, text, zipfile.ZIP_STORED if at % 2 else zipfile.ZIP_DEFLATED)
    return data.getvalue()


noise = b"".join(hashlib.sha256(bytes([i % 256, i // 256])).digest() for i in range(12_000))  # does not pack, so parts are fetched apart
CLEARCOTE = zipped({"chrome.exe": "not a program", "chrome": "not a program", "150.0.1.2.manifest": "x", "locales/en-US.pak": "en", "locales/de.pak": "de", "vulkan/VkLayer_khronos_validation.dll": "x",
                    "deep/er/a.dat": noise})
CAMOUFOX = zipped({"camoucat.exe": "not a program", "camoucat-bin": "not a program", "fonts/big.ttf": noise * 2, "xul.dll": noise, "addons/x.xpi": noise, "nmhproxy.exe": "x",
                   "application.ini": "[App]\nVersion=159.0-beta.1\n", "browser/omni.ja": "x"})
SYSTEMS = ("windows-x64", "linux-x64", "linux-arm64", "macos-arm64")
step = {"clearcote": 0}


def released(name, data, digest):
    return {"name": name, "browser_download_url": f"https://github.com/{name}", "size": len(data), "digest": digest}


def answer(host, place, headers):
    if host == "api.github.com" and "camoufox" in place:
        return 200, {"assets": [released(f"camoucat-159.0-beta.1-{s}.zip", CAMOUFOX, "") for s in ("win.x86_64", "lin.x86_64", "lin.arm64", "mac.arm64", "mac.x86_64")]}
    if host == "api.github.com":
        # Every install meets another trouble: none for this system, no checksum, a wrong one, and then a good file.
        good = "sha256:" + hashlib.sha256(CLEARCOTE).hexdigest()
        if place.endswith("/latest"):
            step["clearcote"] += 1
            if step["clearcote"] == 1:
                return 200, {"assets": [released("clearcote-beos.zip", b"", good)]}
            return 200, {"assets": [released(f"clearcote-{s}.zip", CLEARCOTE, {2: "", 3: "sha256:00"}.get(step["clearcote"], good)) for s in SYSTEMS]}
        return 200, [{"draft": True, "assets": [released(f"clearcote-{s}.zip", CLEARCOTE, good) for s in SYSTEMS]}]
    if host == "github.com":
        data = CAMOUFOX if "camoucat" in place else CLEARCOTE
        wanted = re.fullmatch(r"bytes=(\d+)-(\d+)", headers.get("Range") or "")
        return (206, data[int(wanted[1]):int(wanted[2]) + 1]) if wanted else (200, data)
    if place.endswith("badware.txt"):
        return 403, {}
    if host == "pgl.yoyo.org":
        return 200, b"no list"
    return (404, {}) if host == "nodejs.org" else (200, b"||ads.test^\n" * 9)


def head(path, headers):
    whole = len(CAMOUFOX if "camoucat" in path else CLEARCOTE)
    start, end = map(int, re.fullmatch(r"bytes=(\d+)-(\d+)", headers["Range"]).groups())
    return {"Content-Range": f"bytes {start}-{min(end, whole - 1)}/{whole}", "Content-Type": "application/octet-stream"}


def for_rust(folder):
    return {"MOSSDL_TEST_SOLVERS": str(folder), "PLAYWRIGHT_NODEJS_PATH": shutil.which("node") or "", "CLEARCOTE_DIR": "", "CAMOUFOX_DIR": ""}


def for_python(folder):
    from engine import camoufox_manager, clearcote_manager, node_driver_manager
    step["clearcote"] = 0
    stack = ExitStack()
    stack.callback(step.update, clearcote=0)  # The other side meets the same troubles.
    for change in (patch.object(clearcote_manager, "DEFAULT_INSTALL_DIR", folder / "clearcote"), patch.object(camoufox_manager, "DEFAULT_INSTALL_DIR", folder / "camoufox"),
                   patch.object(node_driver_manager, "DEFAULT_NODE_DIR", folder / "node"), patch.dict(os.environ, for_rust(folder))):
        stack.enter_context(change)
    return stack


def files(folder):
    return sorted((p.relative_to(folder).as_posix(), p.read_bytes()) for p in folder.rglob("*") if p.is_file() and not p.name.startswith(".mossdl"))


def comparable(answer):
    """Each side has folders of its own, and other words for an error of the web."""
    def plain(value, key=""):
        if isinstance(value, dict):
            return {k: plain(v, k) for k, v in value.items()}
        if key == "updated_at":
            return bool(value)
        if key in {"sandbox_dir", "removed_dir"}:
            return bool(value) and Path(value).name.startswith("mossdl-fresh-sandbox-")
        if key == "executable":
            return value and Path(value).name
        return bool(value) if key == "error" else value
    return plain(answer)


def calls(_web):
    for browser in ("clearcote", "camoufox"):
        yield f"{browser}_status", {}
        yield f"{browser}_uninstall", {}
        yield f"{browser}_install_progress", {}
        for _ in range(4 if browser == "clearcote" else 1):
            yield f"{browser}_install", {}
            yield f"{browser}_status", {}
        yield f"{browser}_uninstall", {}
        yield f"{browser}_status", {}
    yield "node_driver_status", {}
    yield "stealth_browsers_install_progress", {}
    yield "stealth_sandbox_status", {}
    yield "stealth_sandbox_enter", {}
    yield "stealth_sandbox_status", {}
    for call in ("node_driver_status", "clearcote_status", "camoufox_status", "stealth_browsers_install_progress"):
        yield call, {}
    yield "stealth_sandbox_exit", {}
    yield "clearcote_status", {"sandbox_dir": str(Path(tempfile.gettempdir()).parent / "elsewhere")}
    yield "adblock_status", {}
    yield "adblock_update", {}
    yield "adblock_status", {}
    yield "camoufox_install", {}  # left there, to compare the files

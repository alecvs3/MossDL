"""Private FFmpeg and extractor updates, using the same network route as the engine."""
from __future__ import annotations

import hashlib
import importlib
import importlib.metadata
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from urllib.parse import urlsplit

from packaging.specifiers import SpecifierSet
from packaging.version import Version

from . import route_http
from .archive_backend import find_archive_worker
from .platform import run_subprocess
from .component_download import download_verified
from .ffmpeg_wheels import WHEELS
from .media_tools import ffmpeg_version, ytdlp_version

log = logging.getLogger(__name__)
PACKAGES = ("yt-dlp", "yt-dlp-ejs", "gallery-dl")


def _rar_status():
    """Report built-in pure-Rust RAR support (`mossdl-archive`) and optional external 7-Zip fallback."""
    worker = find_archive_worker()
    if not worker:
        raise RuntimeError("Archive worker unavailable")
    seven_zip_path: str | None = None
    seven_zip_ok = False
    try:
        result = run_subprocess([str(worker), "--seven-zip-path"], capture_output=True, host_env=True,
                                encoding="utf-8", timeout=5, check=True)
        path = json.loads(result.stdout)
        if path:
            if not isinstance(path, str) or not Path(path).is_absolute():
                raise ValueError("Invalid 7-Zip path from archive worker")
            seven_zip_path = path
            info = run_subprocess([path, "i"], host_env=True, capture_output=True, timeout=5, check=True)
            formats = set(re.findall(rb"\bRar5?\b", info.stdout))
            if formats == {b"Rar", b"Rar5"}:
                seven_zip_ok = True
            else:
                log.warning("7-Zip lacks RAR support", extra={"candidate": path})
    except ValueError:
        raise
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("7-Zip fallback check failed: %s", exc, extra={"candidate": seven_zip_path})
    status: dict[str, object] = {
        "available": True,
        "builtin": True,
        "engine": "mossdl-archive",
        "seven_zip_available": seven_zip_ok,
    }
    if seven_zip_path:
        status["path"] = seven_zip_path
    return status


def _installed(name):
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _release(name, version=""):
    suffix = f"/{version}" if version else ""
    with route_http.urlopen(f"https://pypi.org/pypi/{name}{suffix}/json", timeout=25) as response:
        data = json.loads(response.read(8_000_000))
    info = data["info"]
    if info["name"].lower().replace("_", "-") != name or info.get("yanked"):
        raise ValueError(f"Invalid release for {name}")
    if platform.python_version() not in SpecifierSet(info.get("requires_python") or ""):
        raise ValueError(f"{name} needs Python {info['requires_python']}. Update MossDL first.")
    return data


def _stage(root, name, data, notify):
    version = str(Version(data["info"]["version"]))
    filename = f"{name.replace('-', '_')}-{version}-py3-none-any.whl"
    item = next((v for v in data["urls"] if v["filename"] == filename and not v["yanked"]), None)
    if not item or urlsplit(item["url"])[:2] != ("https", "files.pythonhosted.org"):
        raise ValueError(f"No compatible PyPI wheel for {name}")
    digest = item["digests"]["sha256"]
    if not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError(f"Invalid digest for {name}")
    target = root / filename
    if not target.exists() or hashlib.sha256(target.read_bytes()).hexdigest() != digest:
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            path = Path(tmp) / filename
            download_verified(item["url"], path, digest, notify, label=name, max_bytes=16 << 20)
            with zipfile.ZipFile(path) as archive:
                if name.replace("-", "_") + "/__init__.py" not in archive.namelist():
                    raise ValueError(f"Incomplete wheel for {name}")
            path.replace(target)
    return {"file": filename, "sha256": digest, "version": version}


def _activate(root):
    """Only load newer, intact wheels. Never overwrite the frozen distribution."""
    manifest = root / "active.json"
    if not manifest.exists():
        return True
    paths = []
    before = set(sys.modules)
    try:
        entries = json.loads(manifest.read_text())
        for name, entry in entries.items():
            version = Version(entry["version"])
            filename = f"{name.replace('-', '_')}-{version}-py3-none-any.whl"
            if name not in PACKAGES or filename != entry["file"]:
                raise ValueError("Invalid extractor manifest")
            if version > Version(_installed(name) or "0"):
                path = root / filename
                if hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
                    raise ValueError(f"Damaged {name} update")
                paths.append(str(path))
        sys.path[:0] = paths
        if paths:
            for module in ("yt_dlp", "gallery_dl.extractor", "yt_dlp_ejs"):
                importlib.import_module(module)
        return True
    except Exception:
        log.exception("Extractor activation failed, using bundled versions")
        for path in paths:
            if path in sys.path:
                sys.path.remove(path)
        for key in set(sys.modules) - before:
            if key.split(".")[0] in {"yt_dlp", "yt_dlp_ejs", "gallery_dl"}:
                sys.modules.pop(key, None)
        manifest.replace(root / "rejected.json")
        return False


class MediaComponents:
    def __init__(self, root: Path):
        self.root = root
        self.auto = root / "auto-update"
        self.lock = threading.Lock()
        self.state = {"running": False, "percent": 0, "message": "", "error": "", "restart": False}

    def initialize(self):
        os.environ["MOSSDL_MEDIA_DIR"] = str(self.root)
        try:
            self._initialize_updates()
        except OSError as exc:
            log.exception("Could not initialize optional media updates")
            self.state["error"] = str(exc)

    def _initialize_updates(self):
        if not _activate(self.root):
            self.state["error"] = "Failed to load an extractor update. Using bundled versions."
            self.auto.unlink(missing_ok=True)
            return
        if self.auto.exists() and time.time() - self.auto.stat().st_mtime > 86400:
            self.auto.touch()
            self.request({"action": "update", "auto_triggered": True})

    def request(self, params):
        if params.get("action") == "rar_status":
            return _rar_status()
        with self.lock:
            action = params.get("action", "status")
            if action == "auto":
                self.root.mkdir(parents=True, exist_ok=True)
                if params.get("enabled") is True:
                    self.auto.touch()
                    os.utime(self.auto, (0, 0))
                else:
                    self.auto.unlink(missing_ok=True)
            elif action in ("ffmpeg", "update") and not self.state["running"]:
                self.state.update(running=True, percent=0, message="", error="", action=action)
                auto_triggered = bool(params.get("auto_triggered"))
                threading.Thread(
                    target=self._run,
                    args=(action, auto_triggered),
                    daemon=True,
                    name="media-components",
                ).start()
            elif action not in ("status", "ffmpeg", "update"):
                raise ValueError("Unknown media component action")
            return {**self.state, "auto": self.auto.exists(), "gallery": _installed("gallery-dl")}

    def _progress(self, pct, message):
        with self.lock:
            self.state.update(percent=pct, message=message)

    def _run(self, action, auto_triggered=False):
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            if action == "ffmpeg":
                self._ffmpeg()
            else:
                if auto_triggered:
                    from .media_helpers_policy import is_metered_connection
                    if is_metered_connection():
                        log.info("[MEDIA_AUTO_UPDATE_DEFERRED] skipping automatic extractor update on metered connection")
                        return
                updated = self._extractors()
                with self.lock:
                    self.state["restart"] = updated
                    if self.auto.exists():
                        self.auto.touch()
            self._progress(100, "")
        except Exception as exc:
            log.exception("Media component installation failed: %s", action)
            with self.lock:
                self.state.update(error=str(exc), message="")
        finally:
            with self.lock:
                self.state["running"] = False

    def _ffmpeg(self):
        arch = platform.machine().lower()
        arch = {"amd64": "x86_64", "aarch64": "arm64"}.get(arch, arch)
        key = f"{sys.platform}-{arch}"
        if key not in WHEELS:
            raise RuntimeError(f"No FFmpeg package for {key}. Select a local binary in Media settings.")
        url, digest = WHEELS[key]
        with tempfile.TemporaryDirectory(dir=self.root) as tmp:
            wheel = Path(tmp) / "ffmpeg.whl"
            binary = Path(tmp) / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
            download_verified(url, wheel, digest, self._progress, label="FFmpeg", max_bytes=100 << 20)
            self._progress(90, "FFmpeg")
            with zipfile.ZipFile(wheel) as archive:
                members = [m for m in archive.infolist() if m.filename.startswith("imageio_ffmpeg/binaries/ffmpeg-")]
                if len(members) != 1 or members[0].file_size > 256 << 20:
                    raise ValueError("Invalid FFmpeg package")
                with archive.open(members[0]) as src, binary.open("wb") as dest:
                    shutil.copyfileobj(src, dest)
            binary.chmod(0o755)
            if not ffmpeg_version(str(binary)):
                raise RuntimeError("FFmpeg failed its version check")
            binary.replace(self.root / binary.name)

    def _extractors(self):
        active = self.root / "active.json"
        entries = json.loads(active.read_text()) if active.exists() else {}
        changed = False
        yt = _release("yt-dlp")
        requirements = yt["info"].get("requires_dist") or []
        pin = next((m[1] for dep in requirements if (m := re.match(r"yt-dlp-ejs==([\d.]+)", dep))), "")
        for name, data in zip(PACKAGES, (yt, _release("yt-dlp-ejs", pin), _release("gallery-dl"))):
            if Version(data["info"]["version"]) > Version(_installed(name) or "0"):
                entries[name] = _stage(self.root, name, data, self._progress)
                changed = True
        if changed:
            manifest = self.root / "pending.json"
            manifest.write_text(json.dumps(entries))
            manifest.replace(self.root / "active.json")
        return changed

    def update_legacy(self):
        prev = ytdlp_version()
        with self.lock:
            if self.state["running"]:
                raise RuntimeError("Media installation in progress")
            self.state["running"] = True
        self._run("update")
        if self.state["error"]:
            raise RuntimeError(self.state["error"])
        return {"ok": True, "previous_version": prev, "version": prev, "updated": self.state["restart"],
                "restart_recommended": self.state["restart"]}

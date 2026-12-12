"""Clearcote browser solver lifecycle manager."""

from __future__ import annotations

import hashlib
import importlib
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable, Optional

from .node_driver_manager import default_solver_root, ensure_env_node_path, ensure_node_driver, get_fresh_sandbox_root
from .remote_zip import RangeNotSupportedError, _safe_extract_path, extract_remote_zip_filtered, write_zip_member
from .telemetry import telemetry_bus

logger = logging.getLogger(__name__)

CLEARCOTE_REPO = "clearcotelabs/clearcote-browser"
DEFAULT_INSTALL_DIR = default_solver_root() / "clearcote"


def get_system_chrome_candidates() -> list[str]:
    """Return platform-appropriate system Chrome/Chromium binary paths."""
    if sys.platform == "win32":
        return [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        ]
    if sys.platform == "darwin":
        return [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            str(Path.home() / "Applications" / "Google Chrome.app" / "Contents" / "MacOS" / "Google Chrome"),
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ]
    candidates = [
        "/usr/bin/google-chrome",
        "/usr/bin/google-chrome-stable",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
    ]
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found and found not in candidates:
            candidates.append(found)
    return candidates


def is_clearcote_stripped_member(member_path: str) -> bool:
    """Return True if a Clearcote archive member should be omitted (non-en locales, debug DLLs)."""
    fn = member_path.replace("\\", "/")
    if "locales/" in fn:
        base = fn.split("/")[-1].lower()
        if base and base != "en-us.pak":
            return True
    lower = fn.lower()
    if "vklayer_khronos_validation" in lower or "vkicd_mock_icd" in lower:
        return True
    return False


def get_clearcote_dir() -> Path:
    sandbox = get_fresh_sandbox_root()
    if sandbox is not None:
        return sandbox / "clearcote"
    base = os.environ.get("CLEARCOTE_DIR")
    if base and Path(base).exists():
        return Path(base)
    return DEFAULT_INSTALL_DIR


_VERIFIED_EXE_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}
_MANIFEST_NAME = ".mossdl-clearcote.json"
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+\.\d+$")


def _exe_fingerprint(exe: Path) -> tuple[str, int, int]:
    st = exe.stat()
    return (str(exe), st.st_size, st.st_mtime_ns)


def _detect_chromium_version_fast(exe: Path) -> Optional[str]:
    """Read Chromium's side-by-side <version>.manifest filename without spawning a process."""
    try:
        for manifest in exe.parent.glob("*.manifest"):
            if _VERSION_RE.match(manifest.stem):
                return manifest.stem
    except OSError:
        pass
    return None


def _read_status_manifest(exe: Path, fp: tuple[str, int, int]) -> Optional[dict[str, Any]]:
    manifest_path = exe.parent / _MANIFEST_NAME
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (
        isinstance(data, dict)
        and data.get("exe_path") == fp[0]
        and data.get("exe_size") == fp[1]
        and data.get("exe_mtime_ns") == fp[2]
        and isinstance(data.get("size_mb"), (int, float))
    ):
        # Legacy manifests also stamped file-only checks as verified.
        verification = data.get("verification", "discovered")
        if verification not in ("discovered", "verified", "failed"):
            return None
        return {
            "installed": verification != "failed",
            "verification": verification,
            "executable": fp[0],
            "version": data.get("version"),
            "size_mb": round(float(data["size_mb"]), 1),
            "can_run": verification != "failed",
        }
    return None


def _write_status_manifest(exe: Path, fp: tuple[str, int, int], result: dict[str, Any]) -> None:
    manifest_path = exe.parent / _MANIFEST_NAME
    payload = {
        "exe_path": fp[0],
        "exe_size": fp[1],
        "exe_mtime_ns": fp[2],
        "version": result.get("version"),
        "size_mb": result.get("size_mb"),
        "can_run": result["can_run"],
        "verification": result["verification"],
    }
    if result["verification"] == "verified":
        payload["verified_at"] = time.time()
    try:
        manifest_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except OSError as exc:
        logger.debug("Could not write Clearcote status manifest: %s", exc)


def get_clearcote_executable() -> Optional[Path]:
    # 1. Custom or default install dir
    cdir = get_clearcote_dir()
    if sys.platform == "win32":
        names = ("chrome.exe", "clearcote.exe")
        globs = ("*/chrome.exe", "*/clearcote.exe")
    elif sys.platform == "darwin":
        names = ("clearcote", "chrome")
        globs = (
            "*.app/Contents/MacOS/*",
            "*/*.app/Contents/MacOS/*",
            "*/chrome",
            "*/clearcote",
        )
    else:
        names = ("chrome", "clearcote", "chrome-wrapper")
        globs = ("*/chrome", "*/clearcote")

    for name in names:
        exe = cdir / name
        if exe.exists() and exe.is_file():
            return exe
    for pattern in globs:
        for p in sorted(cdir.glob(pattern)):
            if p.exists() and p.is_file() and (sys.platform == "win32" or os.access(p, os.X_OK)):
                return p

    # In fresh-install sandbox mode, ignore host PATH and system Clearcote installs.
    if get_fresh_sandbox_root() is not None:
        return None

    # 2. System PATH check
    path_bins = ("clearcote", "clearcote.exe", "chrome.exe") if sys.platform == "win32" else ("clearcote",)
    for bin_name in path_bins:
        found = shutil.which(bin_name)
        if found:
            p = Path(found)
            if bin_name.startswith("clearcote") or "clearcote" in str(p).lower():
                if p.exists() and p.is_file():
                    return p

    # 3. Standard OS locations
    if sys.platform == "win32":
        candidates = [
            Path(os.environ.get("LOCALAPPDATA", "")) / "Clearcote" / "chrome.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Clearcote" / "chrome.exe",
            Path(os.environ.get("PROGRAMFILES", "")) / "Clearcote" / "chrome.exe",
            Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Clearcote" / "chrome.exe",
            Path(os.environ.get("USERPROFILE", "")) / ".clearcote" / "chrome.exe",
        ]
    elif sys.platform == "darwin":
        candidates = [
            Path("/Applications/Clearcote.app/Contents/MacOS/Clearcote"),
            Path("/Applications/Clearcote.app/Contents/MacOS/Chromium"),
            Path.home() / "Applications" / "Clearcote.app" / "Contents" / "MacOS" / "Clearcote",
            Path.home() / ".clearcote" / "chrome",
        ]
    else:
        candidates = [
            Path.home() / ".clearcote" / "chrome",
            Path.home() / ".local" / "share" / "clearcote" / "chrome",
            Path("/opt/clearcote/chrome"),
        ]
    for c in candidates:
        if c.exists() and c.is_file():
            return c

    return None


def get_clearcote_status(deep_verify: bool = False) -> dict[str, Any]:
    exe = get_clearcote_executable()
    if not exe:
        return {
            "installed": False,
            "executable": None,
            "version": None,
            "size_mb": 0.0,
            "can_run": False,
        }

    try:
        fp = _exe_fingerprint(exe)
    except OSError:
        return {
            "installed": False,
            "executable": None,
            "version": None,
            "size_mb": 0.0,
            "can_run": False,
        }

    if not deep_verify:
        cached = _VERIFIED_EXE_CACHE.get(fp)
        if cached is not None:
            return dict(cached)
        manifest_result = _read_status_manifest(exe, fp)
        if manifest_result is not None:
            _VERIFIED_EXE_CACHE[fp] = manifest_result
            return dict(manifest_result)

    cdir = exe.parent
    try:
        total_size = sum(f.stat().st_size for f in cdir.rglob("*") if f.is_file()) / (1024 * 1024)
    except Exception:
        total_size = 446.5

    exe_str = fp[0]
    version = _detect_chromium_version_fast(exe) or "149.0.7827.114"
    verification = "discovered"
    if deep_verify:
        try:
            ensure_env_node_path()
            from patchright.sync_api import sync_playwright
            with sync_playwright() as pw:
                b = pw.chromium.launch(executable_path=exe_str, headless=True)
                version = b.version
                b.close()
            verification = "verified"
        except Exception as exc:
            logger.warning("Clearcote verification launch failed: %s", exc)
            verification = "failed"

    # Installers use installed to decide whether to skip a retry.
    result = {
        "installed": verification != "failed",
        "verification": verification,
        "executable": exe_str,
        "version": version,
        "size_mb": round(total_size, 1),
        "can_run": verification != "failed",
    }
    _VERIFIED_EXE_CACHE[fp] = result
    _write_status_manifest(exe, fp, result)
    return dict(result)


def install_clearcote(progress_callback: Optional[Callable[[int, str], None]] = None) -> dict[str, Any]:
    target_dir = get_clearcote_dir() if get_fresh_sandbox_root() is not None else DEFAULT_INSTALL_DIR
    target_dir.mkdir(parents=True, exist_ok=True)

    def _notify(pct: int, msg: str) -> None:
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:clearcote_manager",
            message=f"[CLEARCOTE_INSTALL] {pct}% - {msg}",
            context={"percent": pct, "message": msg},
            tier="engine",
        )
        if progress_callback:
            try:
                progress_callback(pct, msg)
            except Exception as exc:  # a broken listener must not abort the install
                telemetry_bus.record(level="WARN", subsystem="engine:clearcote_manager",
                                     message=f"[CLEARCOTE_INSTALL] progress listener failed: {exc}", tier="engine")

    from . import route_http

    _notify(5, "Fetching latest Clearcote release asset metadata...")
    req = urllib.request.Request(
        f"https://api.github.com/repos/{CLEARCOTE_REPO}/releases/latest",
        headers={"User-Agent": "Mozilla/5.0 TransferManager/1.0"}
    )
    data = json.loads(route_http.urlopen(req, timeout=15).read())
    asset_url = None
    asset_name = None
    asset_size = 0
    asset_digest = ""
    arch = platform.machine().lower()
    if sys.platform == "win32":
        platform_tokens = ("windows-x64", "win64", "win-x64")
        platform_label = "Windows x64"
    elif sys.platform == "darwin":
        if arch in ("arm64", "aarch64"):
            platform_tokens = ("macos-arm64", "darwin-arm64", "mac-arm64", "osx-arm64")
            platform_label = "macOS arm64"
        else:
            platform_tokens = ("macos-x64", "darwin-x64", "mac-x64", "macos-x86_64", "darwin-x86_64")
            platform_label = "macOS x64"
    else:
        if arch in ("arm64", "aarch64"):
            platform_tokens = ("linux-arm64", "linux-aarch64")
            platform_label = "Linux arm64"
        else:
            platform_tokens = ("linux-x64", "linux-x86_64", "linux64")
            platform_label = "Linux x64"

    for a in data.get("assets", []):
        name = a["name"].lower()
        if any(tok in name for tok in platform_tokens) and name.endswith(".zip"):
            asset_url = a["browser_download_url"]
            asset_name = a["name"]
            asset_size = a["size"]
            # GitHub publishes "sha256:<hex>" for release assets; verified below when present.
            asset_digest = str(a.get("digest") or "")
            break

    if not asset_url:
        raise RuntimeError(f"No {platform_label} release asset found in latest Clearcote release")

    used_range = False
    try:
        _notify(12, f"Inspecting {asset_name} index via HTTP Range (skipping non-en locales)...")
        summary = extract_remote_zip_filtered(
            asset_url,
            target_dir,
            is_clearcote_stripped_member,
            progress_callback=_notify,
            timeout=45.0,
        )
        used_range = True
        fetched_mb = summary["bytes_fetched"] / (1024 * 1024)
        total_mb = summary["total_archive_bytes"] / (1024 * 1024)
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:clearcote_manager",
            message=(
                f"[CLEARCOTE_INSTALL] Partial-ZIP complete: fetched {fetched_mb:.1f} MB of {total_mb:.1f} MB "
                f"({summary['extracted']} kept, {summary['skipped']} skipped in {summary['requests']} range requests)"
            ),
            context=summary,
            tier="engine",
        )
    except RangeNotSupportedError as exc:
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:clearcote_manager",
            message=f"[CLEARCOTE_INSTALL] Origin does not support Range requests ({exc}); falling back to full download",
            tier="engine",
        )

    if not used_range:
        temp_zip = target_dir / "download.tmp.zip"
        _notify(15, f"Downloading {asset_name}...")

        req_dl = urllib.request.Request(asset_url, headers={"User-Agent": "Mozilla/5.0"})
        with route_http.urlopen(req_dl, timeout=30) as resp, open(temp_zip, "wb") as out:
            total = int(resp.headers.get("Content-Length", asset_size)) or asset_size
            dl = 0
            sha256 = hashlib.sha256()
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                sha256.update(chunk)
                dl += len(chunk)
                pct = 15 + int((dl / total) * 65)
                _notify(pct, f"Downloading: {dl / (1024*1024):.1f} / {total / (1024*1024):.1f} MB")

        if asset_digest.startswith("sha256:") and sha256.hexdigest() != asset_digest.split(":", 1)[1].lower():
            temp_zip.unlink(missing_ok=True)
            raise RuntimeError(f"{asset_name} does not match the checksum GitHub published for it")
        _notify(82, "Unpacking and stripping non-en locales and debug DLLs...")
        with zipfile.ZipFile(temp_zip, "r") as zf:
            for member in zf.infolist():
                if member.is_dir() or is_clearcote_stripped_member(member.filename):
                    continue
                dest = _safe_extract_path(target_dir, member.filename)
                write_zip_member(dest, member, zf.read(member))

        temp_zip.unlink(missing_ok=True)
    _VERIFIED_EXE_CACHE.clear()
    if not ensure_env_node_path():
        _notify(93, "Preparing stealth browser Node driver...")
        ensure_node_driver()
    _notify(95, "Verifying browser execution...")
    status = get_clearcote_status(deep_verify=True)
    if not status.get("can_run"):
        raise RuntimeError("Clearcote verification launch failed after extraction")

    _notify(100, "Clearcote Chromium installed successfully!")
    return status


def uninstall_clearcote() -> bool:
    _VERIFIED_EXE_CACHE.clear()
    target = DEFAULT_INSTALL_DIR
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:clearcote_manager",
            message="[CLEARCOTE_UNINSTALL] Clearcote solver directory removed",
            tier="engine",
        )
        return True
    return False

class InstallJob:
    """One background install at a time, with its real progress for the UI to poll."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state: dict[str, Any] = {"running": False, "percent": 0, "message": "", "error": None, "status": None}

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def _update(self, percent: int, message: str) -> None:
        with self._lock:
            self._state.update(percent=percent, message=message)

    def _run(self) -> None:
        try:
            status = install_clearcote(progress_callback=self._update)
            with self._lock:
                self._state.update(running=False, percent=100, status=status)
        except Exception as exc:
            telemetry_bus.record(level="ERROR", subsystem="engine:clearcote_manager",
                                 message=f"[CLEARCOTE_INSTALL] failed: {exc}", tier="engine")
            with self._lock:
                self._state.update(running=False, error=str(exc))

    def start(self) -> dict[str, Any]:
        with self._lock:
            if not self._state["running"]:
                self._state = {"running": True, "percent": 0, "message": "Starting", "error": None, "status": None}
                threading.Thread(target=self._run, daemon=True, name="clearcote-install").start()
            return dict(self._state)


install_job = InstallJob()

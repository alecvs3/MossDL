"""Clearcote browser solver lifecycle manager."""

from __future__ import annotations

import importlib
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable, Optional

from .node_driver_manager import default_solver_root, ensure_env_node_path, ensure_node_driver, get_fresh_sandbox_root
from .component_download import download_verified
from .remote_zip import _safe_extract_path, write_zip_member
from .telemetry import telemetry_bus

logger = logging.getLogger(__name__)

CLEARCOTE_REPO = "clearcotelabs/clearcote-browser"
CLEARCOTE_MACOS_ARM64_FALLBACK_TAG = "v0.1.0-pre.24"
DEFAULT_INSTALL_DIR = default_solver_root() / "clearcote"
_CLEARCOTE_ARCHIVE_SUFFIXES = (".zip", ".tar.xz", ".tar.gz")


def is_clearcote_platform_supported(
    plat: str | None = None,
    machine: str | None = None,
) -> tuple[bool, Optional[str]]:
    """Return (supported, reason) for Clearcote browser availability on this OS/arch."""
    p = (plat or sys.platform).lower()
    m = (machine or platform.machine()).lower()
    if p == "darwin" and m not in ("arm64", "aarch64"):
        return False, "Clearcote does not publish macOS Intel (x64) builds; use Camoufox instead."
    return True, None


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
    """Return True if a Clearcote archive member should be omitted (non-en locales, debug DLLs, unused binaries)."""
    fn = member_path.replace("\\", "/")
    base = fn.split("/")[-1].lower()
    if "locales/" in fn:
        if base and base != "en-us.pak":
            return True
    lower = fn.lower()
    if "vklayer_khronos_validation" in lower or "vkicd_mock_icd" in lower:
        return True
    if base in ("clearcote_lab.exe", "clearcote_lab"):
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
    supported, unsupported_reason = is_clearcote_platform_supported()
    exe = get_clearcote_executable()
    if not exe:
        res: dict[str, Any] = {
            "installed": False,
            "executable": None,
            "version": None,
            "size_mb": 0.0,
            "can_run": False,
            "supported": supported,
        }
        if unsupported_reason:
            res["unsupported_reason"] = unsupported_reason
        return res

    try:
        fp = _exe_fingerprint(exe)
    except OSError:
        res = {
            "installed": False,
            "executable": None,
            "version": None,
            "size_mb": 0.0,
            "can_run": False,
            "supported": supported,
        }
        if unsupported_reason:
            res["unsupported_reason"] = unsupported_reason
        return res

    if not deep_verify:
        cached = _VERIFIED_EXE_CACHE.get(fp)
        if cached is not None:
            out = dict(cached)
            out["supported"] = supported
            if unsupported_reason:
                out["unsupported_reason"] = unsupported_reason
            return out
        manifest_result = _read_status_manifest(exe, fp)
        if manifest_result is not None:
            manifest_result["supported"] = supported
            if unsupported_reason:
                manifest_result["unsupported_reason"] = unsupported_reason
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
    result: dict[str, Any] = {
        "installed": verification != "failed",
        "verification": verification,
        "executable": exe_str,
        "version": version,
        "size_mb": round(total_size, 1),
        "can_run": verification != "failed",
        "supported": supported,
    }
    if unsupported_reason:
        result["unsupported_reason"] = unsupported_reason
    _VERIFIED_EXE_CACHE[fp] = result
    _write_status_manifest(exe, fp, result)
    return dict(result)


def _match_release_asset(
    release: dict[str, Any],
    platform_tokens: tuple[str, ...],
) -> Optional[tuple[str, str, str]]:
    """Return (download_url, asset_name, digest) for the first matching archive asset."""
    for a in release.get("assets", []):
        raw_name = str(a.get("name") or "")
        name = raw_name.lower()
        if any(tok in name for tok in platform_tokens) and name.endswith(_CLEARCOTE_ARCHIVE_SUFFIXES):
            return (
                str(a["browser_download_url"]),
                raw_name,
                str(a.get("digest") or ""),
            )
    return None


def _fetch_github_json(url: str) -> Any:
    from . import route_http

    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 TransferManager/1.0"},
    )
    return json.loads(route_http.urlopen(req, timeout=15).read())


def _resolve_clearcote_asset(
    platform_tokens: tuple[str, ...],
    *,
    is_macos_arm64: bool = False,
) -> Optional[tuple[str, str, str]]:
    """Resolve the best matching Clearcote archive from latest, recent releases, or pinned macOS tag."""
    latest = _fetch_github_json(f"https://api.github.com/repos/{CLEARCOTE_REPO}/releases/latest")
    if isinstance(latest, dict):
        matched = _match_release_asset(latest, platform_tokens)
        if matched is not None:
            return matched

    # Some releases omit macOS arm64 or Linux arm64; scan recent releases before giving up.
    releases = _fetch_github_json(f"https://api.github.com/repos/{CLEARCOTE_REPO}/releases?per_page=10")
    if isinstance(releases, list):
        for rel in releases:
            if not isinstance(rel, dict) or rel.get("draft"):
                continue
            matched = _match_release_asset(rel, platform_tokens)
            if matched is not None:
                return matched

    if is_macos_arm64:
        pinned = _fetch_github_json(
            f"https://api.github.com/repos/{CLEARCOTE_REPO}/releases/tags/{CLEARCOTE_MACOS_ARM64_FALLBACK_TAG}"
        )
        if isinstance(pinned, dict):
            return _match_release_asset(pinned, platform_tokens)
    return None


def _extract_clearcote_archive(archive_path: Path, target_dir: Path) -> None:
    """Safely unpack a Clearcote .zip, .tar.xz, or .tar.gz archive into target_dir."""
    lower = archive_path.name.lower()
    if lower.endswith(".zip"):
        with zipfile.ZipFile(archive_path, "r") as zf:
            for member in zf.infolist():
                if member.is_dir() or is_clearcote_stripped_member(member.filename):
                    continue
                dest = _safe_extract_path(target_dir, member.filename)
                write_zip_member(dest, member, zf.read(member))
        return

    resolved_root = target_dir.resolve()
    with tarfile.open(archive_path, "r:*") as tf:
        for member in tf.getmembers():
            if member.isdir() or is_clearcote_stripped_member(member.name):
                continue
            dest = _safe_extract_path(target_dir, member.name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            if member.issym():
                link_target = (dest.parent / member.linkname).resolve()
                if not link_target.is_relative_to(resolved_root):
                    raise ValueError(f"Unsafe symlink target in Clearcote archive: {member.name} -> {member.linkname}")
                if dest.exists() or dest.is_symlink():
                    dest.unlink()
                os.symlink(member.linkname, dest)
            elif member.isfile():
                src = tf.extractfile(member)
                if src is None:
                    continue
                with src, open(dest, "wb") as out:
                    shutil.copyfileobj(src, out, length=1024 * 1024)
                if sys.platform != "win32" and member.mode:
                    os.chmod(dest, member.mode & 0o777)


def install_clearcote(progress_callback: Optional[Callable[[int, str], None]] = None) -> dict[str, Any]:
    supported, unsupported_reason = is_clearcote_platform_supported()
    if not supported:
        raise RuntimeError(unsupported_reason or "Clearcote is not supported on this platform")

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

    _notify(5, "Fetching latest Clearcote release asset metadata...")
    arch = platform.machine().lower()
    is_macos_arm64 = False
    if sys.platform == "win32":
        platform_tokens = ("windows-x64", "win64", "win-x64")
        platform_label = "Windows x64"
    elif sys.platform == "darwin":
        if arch in ("arm64", "aarch64"):
            platform_tokens = ("macos-arm64", "darwin-arm64", "mac-arm64", "osx-arm64")
            platform_label = "macOS arm64"
            is_macos_arm64 = True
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

    resolved = _resolve_clearcote_asset(platform_tokens, is_macos_arm64=is_macos_arm64)
    if not resolved:
        raise RuntimeError(f"No {platform_label} release asset found in Clearcote releases")
    asset_url, asset_name, asset_digest = resolved

    # The whole file is fetched even though part of it is not kept: the published
    # checksum covers the whole file, and this is a program that we go on to run.
    algorithm, _, expected = asset_digest.partition(":")
    if algorithm != "sha256" or not expected:
        raise RuntimeError(f"GitHub published no checksum for {asset_name}, so it was not downloaded")
    archive_suffix = next((s for s in _CLEARCOTE_ARCHIVE_SUFFIXES if asset_name.lower().endswith(s)), ".zip")
    temp_archive = target_dir / f"download.tmp{archive_suffix}"
    try:
        download_verified(asset_url, temp_archive, expected, _notify, label=asset_name)
        _notify(87, "Unpacking and stripping non-en locales and debug DLLs...")
        _extract_clearcote_archive(temp_archive, target_dir)
    finally:
        temp_archive.unlink(missing_ok=True)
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

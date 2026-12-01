"""Slim Camoufox (Gecko) browser lifecycle manager.

Manages discovery, stripped installation, and minimal Playwright launch config
for Camoufox as the secondary Explore browser tier after Clearcote.

Stripping cross-OS/CJK font packs (``fonts/``), bundled addons (``addons/``),
and unused ML/desktop binaries cuts an upstream Camoufox install from ~2.48 GB
to ~380 MB on disk (~171 MB zipped) while keeping full Gecko rendering intact.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
import os
import shutil
import sys
import platform
import threading
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable, Optional

from . import route_http
from .remote_zip import RangeNotSupportedError, _safe_extract_path, extract_remote_zip_filtered, write_zip_member
from .telemetry import telemetry_bus

logger = logging.getLogger(__name__)

CAMOUFOX_REPO = "daijro/camoufox"


def _default_camoufox_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "TransferManager" / "solvers" / "camoufox"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "ai.transfer.manager" / "solvers" / "camoufox"
    xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(xdg) / "ai.transfer.manager" / "solvers" / "camoufox"


DEFAULT_INSTALL_DIR = _default_camoufox_dir()

# Directories and files safely excluded when unpacking Camoufox on Windows.
# - fonts/: ~2.06 GB of macOS/Linux/CJK/Emoji font packs (Windows uses native fonts)
# - addons/: ~25.8 MB bundled uBlock Origin (MossDL uses Brave adblock + route filtering)
# - onnxruntime.dll / mozinference.dll: ~14.7 MB local Firefox ML inference
# - desktop-launcher, gmp-clearkey, notification/nmhproxy/private_browsing: unused headless helpers
STRIPPED_DIR_PREFIXES: tuple[str, ...] = (
    "fonts/",
    "addons/",
    "desktop-launcher/",
    "gmp-clearkey/",
)

STRIPPED_FILENAMES: frozenset[str] = frozenset({
    "onnxruntime.dll",
    "mozinference.dll",
    "notification-helper.exe",
    "notificationserver.dll",
    "nmhproxy.exe",
    "private_browsing.exe",
    "private_browsing.visualelementsmanifest.xml",
    "firefox.visualelementsmanifest.xml",
})

_VERIFIED_EXE_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}
_MANIFEST_NAME = ".mossdl-camoufox.json"


def is_stripped_member(member_path: str) -> bool:
    """Return True if a Camoufox archive member should be omitted in a slim install."""
    norm = member_path.replace("\\", "/").lstrip("/")
    if not norm:
        return True
    lower = norm.lower()
    parts = [p for p in lower.split("/") if p]
    if not parts:
        return True
    # Match both root-relative ("fonts/...") and single top-dir wrapped ("camoufox/fonts/...")
    for idx in (0, 1):
        if idx < len(parts):
            sub = "/".join(parts[idx:])
            if any(sub.startswith(prefix) for prefix in STRIPPED_DIR_PREFIXES):
                return True
    if parts[-1] in STRIPPED_FILENAMES:
        return True
    return False


def get_camoufox_dir() -> Path:
    base = os.environ.get("CAMOUFOX_DIR")
    if base and Path(base).exists():
        return Path(base)
    return DEFAULT_INSTALL_DIR


def _exe_fingerprint(exe: Path) -> tuple[str, int, int]:
    st = exe.stat()
    return (str(exe), st.st_size, st.st_mtime_ns)


def _detect_camoufox_version_fast(exe: Path) -> Optional[str]:
    version_file = exe.parent / "version.json"
    try:
        data = json.loads(version_file.read_text(encoding="utf-8"))
        ver = str(data.get("version") or "").strip()
        rel = str(data.get("release") or "").strip()
        if ver and rel:
            return f"{ver}-{rel}"
        if ver:
            return ver
    except (OSError, ValueError):
        pass
    return None


def _read_status_manifest(exe: Path, fp: tuple[str, int, int]) -> Optional[dict[str, Any]]:
    manifest_path = exe.parent / _MANIFEST_NAME
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (
        data.get("exe_path") == fp[0]
        and data.get("exe_size") == fp[1]
        and data.get("exe_mtime_ns") == fp[2]
        and isinstance(data.get("size_mb"), (int, float))
    ):
        return {
            "installed": True,
            "executable": fp[0],
            "version": data.get("version"),
            "size_mb": round(float(data["size_mb"]), 1),
            "can_run": bool(data.get("can_run", True)),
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
        "can_run": bool(result.get("can_run", True)),
        "verified_at": time.time(),
    }
    try:
        manifest_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    except OSError as exc:
        logger.debug("Could not write Camoufox status manifest: %s", exc)


def ensure_playwright_node_path() -> Optional[str]:
    """Point Playwright at Patchright's bundled node.exe if Playwright's own copy was pruned."""
    if os.environ.get("PLAYWRIGHT_NODEJS_PATH"):
        return os.environ["PLAYWRIGHT_NODEJS_PATH"]
    node_name = "node.exe" if sys.platform == "win32" else "node"
    try:
        import playwright
        pw_node = Path(inspect.getfile(playwright)).parent / "driver" / node_name
        if pw_node.is_file():
            return str(pw_node)
    except Exception:
        pass
    try:
        import patchright
        pr_node = Path(inspect.getfile(patchright)).parent / "driver" / node_name
        if pr_node.is_file():
            os.environ["PLAYWRIGHT_NODEJS_PATH"] = str(pr_node)
            return str(pr_node)
    except Exception:
        pass
    return None


def camoufox_launch_env() -> dict[str, str]:
    """Return environment variables for launching Camoufox without the camoufox pip package."""
    env = dict(os.environ)
    if sys.platform == "darwin":
        cfg = {"navigator.platform": "MacIntel", "navigator.oscpu": "Intel Mac OS X 10.15"}
    elif sys.platform == "win32":
        cfg = {"navigator.platform": "Win32", "navigator.oscpu": "Windows NT 10.0; Win64; x64"}
    else:
        cfg = {"navigator.platform": "Linux x86_64", "navigator.oscpu": "Linux x86_64"}
    env["CAMOU_CONFIG_1"] = json.dumps(cfg)
    return env


def get_camoufox_executable() -> Optional[Path]:
    """Locate Camoufox binary in managed install dir, CAMOUFOX_DIR, local cache, or PATH."""
    if sys.platform == "win32":
        exe_name = "camoufox.exe"
        rel_patterns = (exe_name, f"*/{exe_name}")
    elif sys.platform == "darwin":
        exe_name = "camoufox"
        rel_patterns = (
            "Camoufox.app/Contents/MacOS/camoufox",
            "*/Camoufox.app/Contents/MacOS/camoufox",
            exe_name,
            f"*/{exe_name}",
        )
    else:
        exe_name = "camoufox-bin"
        rel_patterns = (exe_name, f"*/{exe_name}")

    # 1. Custom or managed slim install dir
    cdir = get_camoufox_dir()
    for pattern in rel_patterns:
        for p in sorted(cdir.glob(pattern), reverse=True):
            if p.is_file():
                return p

    # 2. Existing upstream Camoufox user cache (newest version first)
    cache_roots: list[Path] = []
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            cache_roots.append(Path(local_app) / "camoufox" / "camoufox" / "Cache")
    elif sys.platform == "darwin":
        cache_roots.append(Path.home() / "Library" / "Caches" / "camoufox")
    else:
        xdg_cache = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
        cache_roots.append(xdg_cache / "camoufox")

    for cache_root in cache_roots:
        if not cache_root.exists():
            continue
        for pattern in (*rel_patterns, f"browsers/*/*/{exe_name}"):
            matches = sorted(cache_root.glob(pattern), key=lambda p: p.stat().st_mtime_ns if p.is_file() else 0, reverse=True)
            for m in matches:
                if m.is_file():
                    return m

    # 3. System PATH
    for bin_name in (exe_name, "camoufox"):
        found = shutil.which(bin_name)
        if found and Path(found).is_file():
            return Path(found)

    return None


def get_camoufox_status(deep_verify: bool = False) -> dict[str, Any]:
    exe = get_camoufox_executable()
    if not exe:
        return {"installed": False, "executable": None, "version": None, "size_mb": 0.0, "can_run": False}

    try:
        fp = _exe_fingerprint(exe)
    except OSError:
        return {"installed": False, "executable": None, "version": None, "size_mb": 0.0, "can_run": False}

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
    except OSError:
        total_size = 380.0

    exe_str = fp[0]
    version = _detect_camoufox_version_fast(exe) or "unknown"
    if deep_verify:
        can_run = False
        try:
            ensure_playwright_node_path()
            from playwright.sync_api import sync_playwright
            with sync_playwright() as pw:
                browser = pw.firefox.launch(executable_path=exe_str, headless=True, env=camoufox_launch_env())
                version = browser.version or version
                browser.close()
                can_run = True
        except Exception as exc:
            logger.warning("Camoufox verification launch failed: %s", exc)
            can_run = False
    else:
        can_run = exe.is_file()

    result = {
        "installed": True,
        "executable": exe_str,
        "version": version,
        "size_mb": round(total_size, 1),
        "can_run": can_run,
    }
    _VERIFIED_EXE_CACHE[fp] = result
    _write_status_manifest(exe, fp, result)
    return dict(result)


def extract_slim_camoufox(archive_path: Path, target_dir: Path) -> tuple[int, int]:
    """Extract a Camoufox zip into target_dir, stripping fonts, addons, and unused helpers.

    Returns (extracted_files, skipped_files).
    """
    extracted = 0
    skipped = 0
    target_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive_path, "r") as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            if is_stripped_member(member.filename):
                skipped += 1
                continue
            dest = _safe_extract_path(target_dir, member.filename)
            write_zip_member(dest, member, zf.read(member))
            extracted += 1
    return extracted, skipped


def install_camoufox(
    progress_callback: Optional[Callable[[int, str], None]] = None,
    asset_url: Optional[str] = None,
) -> dict[str, Any]:
    """Download and unpack a slim Camoufox install into DEFAULT_INSTALL_DIR."""
    target_dir = DEFAULT_INSTALL_DIR
    target_dir.mkdir(parents=True, exist_ok=True)

    def _notify(pct: int, msg: str) -> None:
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:camoufox_manager",
            message=f"[CAMOUFOX_INSTALL] {pct}% - {msg}",
            context={"percent": pct, "message": msg},
            tier="engine",
        )
        if progress_callback:
            try:
                progress_callback(pct, msg)
            except Exception as exc:
                telemetry_bus.record(
                    level="WARN",
                    subsystem="engine:camoufox_manager",
                    message=f"[CAMOUFOX_INSTALL] progress listener failed: {exc}",
                    tier="engine",
                )

    resolved_url = asset_url or os.environ.get("CAMOUFOX_RELEASE_URL")
    asset_name = "camoufox-slim-win-x64.zip"
    asset_size = 0
    asset_digest = ""

    if not resolved_url:
        _notify(5, "Fetching latest Camoufox release metadata...")
        req = urllib.request.Request(
            f"https://api.github.com/repos/{CAMOUFOX_REPO}/releases/latest",
            headers={"User-Agent": "Mozilla/5.0 TransferManager/1.0"},
        )
        data = json.loads(route_http.urlopen(req, timeout=15).read())
        arch = platform.machine().lower()
        if sys.platform == "win32":
            asset_token = "win.x86_64"
            platform_label = "Windows x86_64"
        elif sys.platform == "darwin":
            asset_token = "mac.arm64" if arch in ("arm64", "aarch64") else "mac.x86_64"
            platform_label = f"macOS {arch}"
        else:
            asset_token = "lin.arm64" if arch in ("arm64", "aarch64") else "lin.x86_64"
            platform_label = f"Linux {arch}"
        for a in data.get("assets", []):
            name = str(a.get("name") or "").lower()
            if asset_token in name and name.endswith(".zip"):
                resolved_url = a["browser_download_url"]
                asset_name = a["name"]
                asset_size = int(a.get("size") or 0)
                asset_digest = str(a.get("digest") or "")
                break
        if not resolved_url:
            raise RuntimeError(f"No {platform_label} release asset found in latest Camoufox release")

    extracted = 0
    skipped = 0
    used_range = False
    try:
        _notify(12, f"Inspecting {asset_name} index via HTTP Range (skipping cross-OS fonts)...")
        summary = extract_remote_zip_filtered(
            resolved_url,
            target_dir,
            is_stripped_member,
            progress_callback=_notify,
            timeout=60.0,
        )
        extracted = summary["extracted"]
        skipped = summary["skipped"]
        used_range = True
        fetched_mb = summary["bytes_fetched"] / (1024 * 1024)
        total_mb = summary["total_archive_bytes"] / (1024 * 1024)
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:camoufox_manager",
            message=(
                f"[CAMOUFOX_INSTALL] Partial-ZIP complete: fetched {fetched_mb:.1f} MB of {total_mb:.1f} MB "
                f"({extracted} kept, {skipped} skipped in {summary['requests']} range requests)"
            ),
            context=summary,
            tier="engine",
        )
    except RangeNotSupportedError as exc:
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:camoufox_manager",
            message=f"[CAMOUFOX_INSTALL] Origin does not support Range requests ({exc}); falling back to full download",
            tier="engine",
        )

    if not used_range:
        temp_zip = target_dir / "download.tmp.zip"
        _notify(15, f"Downloading {asset_name}...")
        req_dl = urllib.request.Request(resolved_url, headers={"User-Agent": "Mozilla/5.0"})
        with route_http.urlopen(req_dl, timeout=60) as resp, open(temp_zip, "wb") as out:
            total = int(resp.headers.get("Content-Length", asset_size) or asset_size or 1)
            dl = 0
            sha256 = hashlib.sha256()
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                sha256.update(chunk)
                dl += len(chunk)
                pct = min(80, 15 + int((dl / total) * 65))
                _notify(pct, f"Downloading: {dl / (1024*1024):.1f} / {total / (1024*1024):.1f} MB")

        if asset_digest.startswith("sha256:") and sha256.hexdigest() != asset_digest.split(":", 1)[1].lower():
            temp_zip.unlink(missing_ok=True)
            raise RuntimeError(f"{asset_name} does not match the checksum GitHub published for it")

        _notify(82, "Unpacking slim Camoufox (stripping cross-OS fonts, addons, and ML DLLs)...")
        extracted, skipped = extract_slim_camoufox(temp_zip, target_dir)
        temp_zip.unlink(missing_ok=True)
    _VERIFIED_EXE_CACHE.clear()
    _notify(95, f"Verifying Camoufox execution ({extracted} kept, {skipped} stripped)...")
    status = get_camoufox_status(deep_verify=True)
    if not status.get("can_run"):
        raise RuntimeError("Camoufox verification launch failed after extraction")

    _notify(100, "Camoufox Gecko installed successfully!")
    return status


def uninstall_camoufox() -> bool:
    _VERIFIED_EXE_CACHE.clear()
    target = DEFAULT_INSTALL_DIR
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)
        telemetry_bus.record(
            level="INFO",
            subsystem="engine:camoufox_manager",
            message="[CAMOUFOX_UNINSTALL] Camoufox solver directory removed",
            tier="engine",
        )
        return True
    return False


class CamoufoxInstallJob:
    """One background Camoufox install at a time, with progress for the UI to poll."""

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
            status = install_camoufox(progress_callback=self._update)
            with self._lock:
                self._state.update(running=False, percent=100, status=status)
        except Exception as exc:
            telemetry_bus.record(
                level="ERROR",
                subsystem="engine:camoufox_manager",
                message=f"[CAMOUFOX_INSTALL] failed: {exc}",
                tier="engine",
            )
            with self._lock:
                self._state.update(running=False, error=str(exc))

    def start(self) -> dict[str, Any]:
        with self._lock:
            if not self._state["running"]:
                self._state = {"running": True, "percent": 0, "message": "Starting", "error": None, "status": None}
                threading.Thread(target=self._run, daemon=True, name="camoufox-install").start()
            return dict(self._state)


install_job = CamoufoxInstallJob()

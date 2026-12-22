"""On-demand Node.js driver manager shared by Patchright (Clearcote) and Playwright (Camoufox).

Both Patchright and Playwright honor ``PLAYWRIGHT_NODEJS_PATH`` natively. By
stripping the ~88 MB bundled Node binary from the base installer and reusing
system Node (>= 20) or fetching only the single pinned Node LTS executable on
demand during stealth-browser setup, MossDL cuts ~26-35 MB from every installer.
"""

from __future__ import annotations

import atexit
import inspect
import json
import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable, Optional

from . import route_http
from .component_download import download_verified as _download_verified
from .platform import subprocess_creationflags
from .remote_zip import RangeNotSupportedError, extract_remote_zip_filtered
from .telemetry import telemetry_bus

NODE_LTS_VERSION = "v22.14.0"
# From nodejs.org/dist/v22.14.0/SHASUMS256.txt. Change them together with the version.
_NODE_CHECKSUMS = {
    "node-v22.14.0-darwin-arm64.tar.xz": "4e845cb71b4e897289312743b2e31c405a8a48720655404d82a4dce23fc43527",
    "node-v22.14.0-darwin-x64.tar.xz": "deb5b211c25f3f803cd49c1c3fc3964e6c3725546d7d9608d994270388dcbf02",
    "node-v22.14.0-linux-arm64.tar.xz": "08bfbf538bad0e8cbb0269f0173cca28d705874a67a22f60b57d99dc99e30050",
    "node-v22.14.0-linux-x64.tar.xz": "69b09dba5c8dcb05c4e4273a4340db1005abeafe3927efda2bc5b249e80437ec",
    "node-v22.14.0-win-arm64.zip": "2d71f5f9b2fffa33baa108c07d74b0d24e0c3dd8f441d567772ae0e3dd4b1a22",
    "node-v22.14.0-win-x64.zip": "55b639295920b219bb2acbcfa00f90393a2789095b7323f79475c9f34795f217",
    "win-arm64/node.exe": "b37c6950508f266d066deb91abe2050fcd3f19e34c86ca89eed72efb40090b57",
    "win-x64/node.exe": "33b1bc1a8aca11fd5a4f2699e51019c63c0af30cf437701d07af69be7706771b",
}
MIN_NODE_MAJOR = 20
_MANIFEST_NAME = ".mossdl_node_status.json"
_VERSION_RE = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")
_CHUNK_BYTES = 256 * 1024

_SANDBOX_LOCK = threading.Lock()
_NODE_INSTALL_LOCK = threading.Lock()
_SANDBOX_DIR: Optional[Path] = None
_SAVED_NODE_ENV: Optional[str] = None
_SAVED_NODE_ENV_SET = False


def _is_valid_sandbox_path(path: Path) -> bool:
    """Allow re-attaching only to ephemeral mossdl-fresh-* directories inside system temp."""
    try:
        resolved = path.resolve()
        temp_root = Path(tempfile.gettempdir()).resolve()
        rel = resolved.relative_to(temp_root)
        return bool(rel.parts) and rel.parts[0].startswith("mossdl-fresh-")
    except (OSError, ValueError):
        return False


def attach_fresh_sandbox(sandbox_dir: str | Path) -> dict[str, Any]:
    """Re-attach an existing temp sandbox dir (survives dev engine hot-reloads)."""
    global _SANDBOX_DIR, _SAVED_NODE_ENV, _SAVED_NODE_ENV_SET
    target = Path(sandbox_dir)
    if not _is_valid_sandbox_path(target):
        raise ValueError(f"Refusing non-temp sandbox path: {sandbox_dir}")
    target.mkdir(parents=True, exist_ok=True)
    with _SANDBOX_LOCK:
        if _SANDBOX_DIR is None:
            _SAVED_NODE_ENV_SET = "PLAYWRIGHT_NODEJS_PATH" in os.environ
            _SAVED_NODE_ENV = os.environ.get("PLAYWRIGHT_NODEJS_PATH")
        _SANDBOX_DIR = target
        cur_env = os.environ.get("PLAYWRIGHT_NODEJS_PATH", "")
        if cur_env:
            try:
                Path(cur_env).resolve().relative_to(target.resolve())
            except (OSError, ValueError):
                os.environ.pop("PLAYWRIGHT_NODEJS_PATH", None)
    return {"active": True, "sandbox_dir": str(target)}


def get_fresh_sandbox_root() -> Optional[Path]:
    """Return active isolated dev fresh-install sandbox dir, or None in normal mode."""
    with _SANDBOX_LOCK:
        if _SANDBOX_DIR is not None:
            return _SANDBOX_DIR
    env_dir = os.environ.get("MOSSDL_FRESH_SANDBOX_DIR", "").strip()
    if env_dir:
        return Path(env_dir)
    return None


def is_fresh_sandbox_active() -> bool:
    return get_fresh_sandbox_root() is not None


def _cleanup_sandbox_on_exit() -> None:
    with _SANDBOX_LOCK:
        target = _SANDBOX_DIR
    if target and target.exists():
        shutil.rmtree(target, ignore_errors=True)


atexit.register(_cleanup_sandbox_on_exit)


def enter_fresh_sandbox() -> dict[str, Any]:
    """Create a clean temp solver sandbox pretending zero prerequisites are installed."""
    global _SANDBOX_DIR, _SAVED_NODE_ENV, _SAVED_NODE_ENV_SET
    with _SANDBOX_LOCK:
        if _SANDBOX_DIR is not None:
            shutil.rmtree(_SANDBOX_DIR, ignore_errors=True)
        else:
            _SAVED_NODE_ENV_SET = "PLAYWRIGHT_NODEJS_PATH" in os.environ
            _SAVED_NODE_ENV = os.environ.get("PLAYWRIGHT_NODEJS_PATH")
        _SANDBOX_DIR = Path(tempfile.mkdtemp(prefix="mossdl-fresh-sandbox-"))
        os.environ.pop("PLAYWRIGHT_NODEJS_PATH", None)
        sandbox_path = _SANDBOX_DIR
    return {"active": True, "sandbox_dir": str(sandbox_path)}


def purge_sandbox_files() -> dict[str, Any]:
    """Delete downloaded solver files inside the active sandbox while keeping the sandbox active."""
    root = get_fresh_sandbox_root()
    if root is None:
        return {"cleaned": False, "sandbox_dir": None}
    removed: list[str] = []
    for sub in ("node", "clearcote", "camoufox"):
        p = root / sub
        if p.exists():
            shutil.rmtree(p, ignore_errors=True)
            removed.append(sub)
    os.environ.pop("PLAYWRIGHT_NODEJS_PATH", None)
    return {"cleaned": True, "sandbox_dir": str(root), "removed": removed}


def exit_fresh_sandbox() -> dict[str, Any]:
    """Remove the temp sandbox directory and restore normal solver discovery."""
    global _SANDBOX_DIR, _SAVED_NODE_ENV, _SAVED_NODE_ENV_SET
    with _SANDBOX_LOCK:
        removed_dir = _SANDBOX_DIR
        _SANDBOX_DIR = None
        if removed_dir is not None and removed_dir.exists():
            shutil.rmtree(removed_dir, ignore_errors=True)
        if _SAVED_NODE_ENV_SET and _SAVED_NODE_ENV is not None:
            os.environ["PLAYWRIGHT_NODEJS_PATH"] = _SAVED_NODE_ENV
        else:
            os.environ.pop("PLAYWRIGHT_NODEJS_PATH", None)
        _SAVED_NODE_ENV = None
        _SAVED_NODE_ENV_SET = False
    return {"active": False, "cleaned": True, "removed_dir": str(removed_dir) if removed_dir else None}


def default_solver_root() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "TransferManager" / "solvers"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "ai.transfer.manager" / "solvers"
    xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(xdg) / "ai.transfer.manager" / "solvers"


DEFAULT_NODE_DIR = default_solver_root() / "node"


def _node_bin_name() -> str:
    return "node.exe" if sys.platform == "win32" else "node"


def parse_node_version(raw: str) -> Optional[tuple[int, int, int]]:
    match = _VERSION_RE.search(raw or "")
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def probe_node_version(exe: Path, timeout: float = 5.0) -> Optional[str]:
    if not exe.is_file():
        return None
    try:
        from .platform import host_subprocess_env
        res = subprocess.run(
            [str(exe), "--version"],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=host_subprocess_env(),
            creationflags=subprocess_creationflags(),
        )
        if res.returncode != 0:
            return None
        parsed = parse_node_version(res.stdout.strip())
        if not parsed or parsed[0] < MIN_NODE_MAJOR:
            return None
        return f"v{parsed[0]}.{parsed[1]}.{parsed[2]}"
    except Exception:
        return None


def _bundled_driver_node() -> Optional[Path]:
    bin_name = _node_bin_name()
    for pkg_name in ("patchright", "playwright"):
        try:
            mod = __import__(pkg_name)
            candidate = Path(inspect.getfile(mod)).parent / "driver" / bin_name
            if candidate.is_file():
                return candidate
        except Exception:
            continue
    return None


def get_managed_node_dir() -> Path:
    sandbox = get_fresh_sandbox_root()
    if sandbox is not None:
        return sandbox / "node"
    return DEFAULT_NODE_DIR


def find_compatible_node(*, allow_system: bool = True) -> tuple[Optional[Path], Optional[str], str]:
    """Return ``(path, version, source)`` for the best available Node >= 20 runtime."""
    sandbox = get_fresh_sandbox_root()
    if sandbox is not None:
        managed = sandbox / "node" / _node_bin_name()
        if managed.is_file():
            ver = probe_node_version(managed)
            if ver:
                return managed, ver, "sandbox"
        return None, None, "missing"

    env_path = os.environ.get("PLAYWRIGHT_NODEJS_PATH", "").strip()
    if env_path:
        p = Path(env_path)
        ver = probe_node_version(p)
        if ver:
            return p, ver, "env"

    bundled = _bundled_driver_node()
    if bundled:
        ver = probe_node_version(bundled)
        if ver:
            return bundled, ver, "bundled"

    managed = DEFAULT_NODE_DIR / _node_bin_name()
    if managed.is_file():
        ver = probe_node_version(managed)
        if ver:
            return managed, ver, "managed"

    if allow_system:
        found = shutil.which(_node_bin_name()) or shutil.which("node")
        if found:
            p = Path(found)
            ver = probe_node_version(p)
            if ver:
                return p, ver, "system"

    return None, None, "missing"


def ensure_env_node_path(*, allow_system: bool = True) -> Optional[str]:
    """Ensure ``PLAYWRIGHT_NODEJS_PATH`` points at a working Node >= 20 binary if available."""
    path, _ver, _src = find_compatible_node(allow_system=allow_system)
    if path:
        os.environ["PLAYWRIGHT_NODEJS_PATH"] = str(path)
        return str(path)
    return None


def get_node_driver_status(*, allow_system: bool = True) -> dict[str, Any]:
    path, version, source = find_compatible_node(allow_system=allow_system)
    if not path:
        return {"installed": False, "executable": None, "version": None, "source": "missing", "size_mb": 0.0, "can_run": False}
    try:
        size_mb = round(path.stat().st_size / (1024 * 1024), 1)
    except OSError:
        size_mb = 0.0
    return {
        "installed": True,
        "executable": str(path),
        "version": version,
        "source": source,
        "size_mb": size_mb,
        "can_run": True,
    }


def _platform_archive_name(version: str = NODE_LTS_VERSION) -> tuple[str, str]:
    """Return ``(archive_filename, internal_binary_suffix)`` for the current OS/arch."""
    arch = platform.machine().lower()
    is_arm64 = arch in ("arm64", "aarch64")
    if sys.platform == "win32":
        tag = "win-arm64" if is_arm64 else "win-x64"
        return f"node-{version}-{tag}.zip", "/node.exe"
    if sys.platform == "darwin":
        tag = "darwin-arm64" if is_arm64 else "darwin-x64"
        return f"node-{version}-{tag}.tar.xz", "/bin/node"
    tag = "linux-arm64" if is_arm64 else "linux-x64"
    return f"node-{version}-{tag}.tar.xz", "/bin/node"


def _fetch_checksums(base_url: str, timeout: float = 15.0) -> dict[str, str]:
    req = urllib.request.Request(f"{base_url}/SHASUMS256.txt", headers={"User-Agent": "Mozilla/5.0 MossDL/1.0"})
    with route_http.urlopen(req, timeout=timeout) as resp:
        text = resp.read().decode("utf-8", errors="replace")
    lines = (line.split() for line in text.splitlines())
    return {parts[1].lstrip("*"): parts[0].lower() for parts in lines if len(parts) >= 2}


def ensure_node_driver(
    progress_callback: Optional[Callable[[int, str], None]] = None,
    *,
    allow_system: bool = True,
    base_url: Optional[str] = None,
    version: str = NODE_LTS_VERSION,
) -> dict[str, Any]:
    """Reuse system/existing Node >= 20 or download only the single pinned Node executable."""
    with _NODE_INSTALL_LOCK:
        return _ensure_node_driver_unlocked(
            progress_callback=progress_callback,
            allow_system=allow_system,
            base_url=base_url,
            version=version,
        )


def _ensure_node_driver_unlocked(
    progress_callback: Optional[Callable[[int, str], None]] = None,
    *,
    allow_system: bool = True,
    base_url: Optional[str] = None,
    version: str = NODE_LTS_VERSION,
) -> dict[str, Any]:
    def _notify(pct: int, msg: str) -> None:
        if progress_callback:
            try:
                progress_callback(pct, msg)
            except Exception:
                pass

    existing_path, existing_ver, existing_src = find_compatible_node(allow_system=allow_system)
    if existing_path and existing_ver:
        os.environ["PLAYWRIGHT_NODEJS_PATH"] = str(existing_path)
        _notify(100, f"Using existing Node.js {existing_ver} ({existing_src})")
        return get_node_driver_status(allow_system=allow_system)

    target_dir = get_managed_node_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    bin_name = _node_bin_name()
    dest_bin = target_dir / bin_name

    archive_name, inner_suffix = _platform_archive_name(version)
    dist_base = (base_url or f"https://nodejs.org/dist/{version}").rstrip("/")
    archive_url = f"{dist_base}/{archive_name}"

    checksums = _NODE_CHECKSUMS
    if base_url is not None or version != NODE_LTS_VERSION:
        _notify(5, f"Fetching checksums for Node.js {version}...")
        checksums = _fetch_checksums(dist_base)
    expected_sha = checksums.get(archive_name)
    if not expected_sha:
        raise RuntimeError(f"No checksum is published for {archive_name}")
    # Windows archives are "node-<version>-win-x64.zip"; the program alone is listed as "win-x64/node.exe".
    binary_sha = checksums.get(f"{archive_name.removeprefix(f'node-{version}-').removesuffix('.zip')}/{bin_name}")

    if archive_name.endswith(".zip"):
        used_range = False
        try:
            if not binary_sha:
                raise RangeNotSupportedError(f"no checksum for {bin_name} alone")
            _notify(12, f"Fetching only {bin_name} from {archive_name} via HTTP Range...")
            extract_remote_zip_filtered(
                archive_url,
                target_dir,
                lambda name: not name.replace("\\", "/").lower().endswith(inner_suffix),
                progress_callback=_notify,
                timeout=45.0,
                rename_member=lambda _name: bin_name,
            )
            used_range = dest_bin.is_file()
            if used_range and hashlib.sha256(dest_bin.read_bytes()).hexdigest() != binary_sha:
                dest_bin.unlink(missing_ok=True)
                raise RuntimeError(f"SHA-256 mismatch for {bin_name} from {archive_url}")
        except RangeNotSupportedError:
            used_range = False

        if not used_range:
            tmp = target_dir / "node.tmp.zip"
            _download_verified(archive_url, tmp, expected_sha, _notify)
            with zipfile.ZipFile(tmp, "r") as zf:
                member = next((m for m in zf.infolist() if m.filename.replace("\\", "/").lower().endswith(inner_suffix)), None)
                if not member:
                    tmp.unlink(missing_ok=True)
                    raise RuntimeError(f"{bin_name} not found inside {archive_name}")
                dest_bin.write_bytes(zf.read(member))
            tmp.unlink(missing_ok=True)
    else:
        tmp = target_dir / "node.tmp.tar.xz"
        _download_verified(archive_url, tmp, expected_sha, _notify)
        _notify(88, f"Extracting {bin_name} from {archive_name}...")
        with tarfile.open(tmp, "r:xz") as tf:
            member = next((m for m in tf.getmembers() if m.isfile() and m.name.replace("\\", "/").endswith(inner_suffix)), None)
            if not member:
                tmp.unlink(missing_ok=True)
                raise RuntimeError(f"{bin_name} not found inside {archive_name}")
            src_fh = tf.extractfile(member)
            if src_fh is None:
                tmp.unlink(missing_ok=True)
                raise RuntimeError(f"Could not read {member.name} from {archive_name}")
            with src_fh, open(dest_bin, "wb") as out:
                shutil.copyfileobj(src_fh, out, length=_CHUNK_BYTES)
        tmp.unlink(missing_ok=True)
        os.chmod(dest_bin, 0o755)

    verified_ver = probe_node_version(dest_bin)
    if not verified_ver:
        dest_bin.unlink(missing_ok=True)
        raise RuntimeError(f"Downloaded Node binary failed verification: {dest_bin}")

    os.environ["PLAYWRIGHT_NODEJS_PATH"] = str(dest_bin)
    telemetry_bus.record(
        level="INFO",
        subsystem="engine:node_driver",
        message=f"[NODE_DRIVER] Installed {verified_ver} ({dest_bin.stat().st_size / (1024 * 1024):.1f} MB)",
        context={"version": verified_ver, "path": str(dest_bin)},
        tier="engine",
    )
    _notify(100, f"Node.js {verified_ver} ready")
    return get_node_driver_status(allow_system=allow_system)

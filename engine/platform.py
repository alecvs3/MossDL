"""Small, dependency-free platform contracts shared by local and future clients."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Mapping
from uuid import uuid4

from .tls import drop_injected_ca


API_VERSION = "v1"

_APPIMAGE_STRIP_VARS = (
    "GIO_EXTRA_MODULES",
    "GIO_MODULE_DIR",
    "GDK_PIXBUF_MODULE_FILE",
    "GDK_PIXBUF_MODULEDIR",
    "GTK_PATH",
    "GTK_IM_MODULE_FILE",
    "GTK_EXE_PREFIX",
    "GTK_DATA_PREFIX",
    "GSETTINGS_SCHEMA_DIR",
    "QT_PLUGIN_PATH",
    "QML2_IMPORT_PATH",
    "QT_QPA_PLATFORM_PLUGIN_PATH",
    "GST_PLUGIN_PATH",
    "GST_PLUGIN_SYSTEM_PATH",
    "GST_PLUGIN_SCANNER",
    "PYTHONHOME",
    "PYTHONPATH",
    "PERLLIB",
    "PERL5LIB",
    "APPIMAGE",
    "APPDIR",
    "ARGV0",
    "OWD",
)

_APPIMAGE_FILTER_LIST_VARS = (
    "LD_LIBRARY_PATH",
    "LD_PRELOAD",
    "PATH",
    "XDG_DATA_DIRS",
    "XDG_CONFIG_DIRS",
)


def _path_within_prefix(entry: str, prefix: str) -> bool:
    e = entry.strip().rstrip("/")
    p = prefix.strip().rstrip("/")
    if not e or not p:
        return False
    return e == p or e.startswith(p + "/")


def _filter_colon_paths(raw: str, prefixes: tuple[str, ...]) -> str:
    kept: list[str] = []
    for part in raw.split(":"):
        entry = part.strip()
        if not entry or entry.startswith("/tmp/.mount_"):
            continue
        if any(_path_within_prefix(entry, prefix) for prefix in prefixes):
            continue
        kept.append(entry)
    return ":".join(kept)


def host_subprocess_env(
    base_env: Mapping[str, str] | None = None,
    *,
    platform_name: str | None = None,
    meipass: str | None = None,
) -> dict[str, str]:
    """Return an environment dict safe for spawning external host binaries.

    Inside a Linux AppImage or PyInstaller bundle, `LD_LIBRARY_PATH` and GTK/GLib
    module variables point at older bundled libraries that break host tools
    (`xdg-open`, `gio`, `nemo`, `tailscale`, `expressvpnctl`, `7z`, `node`, etc.).
    """
    env = dict(os.environ if base_env is None else base_env)
    drop_injected_ca(env)
    plat = sys.platform if platform_name is None else platform_name
    if plat == "win32":
        return env

    appdir = (env.get("APPDIR") or "").strip()
    in_appimage = bool(appdir or (env.get("APPIMAGE") or "").strip())
    frozen_root = (
        meipass
        if meipass is not None
        else (str(getattr(sys, "_MEIPASS", "")) if getattr(sys, "frozen", False) else "")
    ).strip()
    strip_prefixes = tuple(p for p in (appdir, frozen_root) if p)

    # PyInstaller saves the pre-bundle LD_LIBRARY_PATH in LD_LIBRARY_PATH_ORIG.
    if "LD_LIBRARY_PATH_ORIG" in env:
        orig = env.pop("LD_LIBRARY_PATH_ORIG")
        cleaned = _filter_colon_paths(orig, strip_prefixes)
        if cleaned:
            env["LD_LIBRARY_PATH"] = cleaned
        else:
            env.pop("LD_LIBRARY_PATH", None)
    elif strip_prefixes and "LD_LIBRARY_PATH" in env:
        cleaned = _filter_colon_paths(env["LD_LIBRARY_PATH"], strip_prefixes)
        if cleaned:
            env["LD_LIBRARY_PATH"] = cleaned
        else:
            env.pop("LD_LIBRARY_PATH", None)

    if in_appimage:
        for var in _APPIMAGE_FILTER_LIST_VARS:
            if var == "LD_LIBRARY_PATH" or var not in env:
                continue
            cleaned = _filter_colon_paths(env[var], strip_prefixes)
            if cleaned:
                env[var] = cleaned
            else:
                env.pop(var, None)
        for var in _APPIMAGE_STRIP_VARS:
            env.pop(var, None)

    return env


def spawn_and_reap(cmd: list[str], **kwargs: Any) -> subprocess.Popen[Any]:
    """Spawn a fire-and-forget host command and reap it on a daemon thread."""
    kwargs.setdefault("stdin", subprocess.DEVNULL)
    kwargs.setdefault("stdout", subprocess.DEVNULL)
    kwargs.setdefault("stderr", subprocess.DEVNULL)
    kwargs.setdefault("creationflags", subprocess_creationflags())
    kwargs.setdefault("env", host_subprocess_env())
    proc = subprocess.Popen(cmd, **kwargs)
    threading.Thread(target=proc.wait, name="subprocess-reaper", daemon=True).start()
    return proc


def open_external_url(url: str) -> bool:
    """Open an http(s) URL in the user's default browser with a sanitized host env."""
    if sys.platform.startswith("linux"):
        xdg = shutil.which("xdg-open", path=host_subprocess_env().get("PATH"))
        if xdg:
            spawn_and_reap([xdg, url])
            return True
    import webbrowser
    return bool(webbrowser.open(url))


def subprocess_creationflags(extra: int = 0) -> int:
    """Return Windows creationflags that suppress console windows on child spawns."""
    if os.name != "nt":
        return 0
    return extra | getattr(subprocess, "CREATE_NO_WINDOW", 0)


def run_subprocess(cmd: list[str], *, host_env: bool = False, **kwargs: Any) -> subprocess.CompletedProcess[Any]:
    """Run a child command safely detached from Python's JSON-RPC stdin pipe."""
    kwargs.setdefault("stdin", subprocess.DEVNULL)
    kwargs.setdefault("creationflags", subprocess_creationflags())
    if host_env:
        kwargs.setdefault("env", host_subprocess_env())
    return subprocess.run(cmd, **kwargs)


@dataclass(slots=True)
class EventEnvelope:
    event_id: str
    event_type: str
    resource_id: str | None
    revision: int | None
    correlation_id: str
    created_at: float
    payload: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def create(cls, event_type: str, resource_id: str | None, payload: dict[str, Any],
               revision: int | None = None, correlation_id: str | None = None) -> "EventEnvelope":
        return cls(str(uuid4()), event_type, resource_id, revision, correlation_id or str(uuid4()), time.time(), payload)

    def to_dict(self) -> dict[str, Any]:
        return {"event_id": self.event_id, "event_type": self.event_type,
                "resource_id": self.resource_id, "revision": self.revision,
                "correlation_id": self.correlation_id, "created_at": self.created_at,
                "payload": self.payload}


@dataclass(slots=True)
class WorkflowJob:
    id: str
    kind: str
    state: str = "queued"
    steps: list[dict[str, Any]] = field(default_factory=list)
    progress: float = 0.0
    error: str | None = None
    revision: int = 0
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "state": self.state, "steps": self.steps,
                "progress": self.progress, "error": self.error, "revision": self.revision,
                "created_at": self.created_at, "updated_at": self.updated_at}


def request_hash(params: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(params, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def api_description() -> dict[str, Any]:
    return {"name": "transfer-manager", "version": API_VERSION,
            "resource_types": ["tasks", "accounts", "links", "collections", "media", "events", "workflows", "providers"],
            "features": {"idempotency": True, "optimistic_concurrency": True,
                          "loopback_default": True, "secret_refs_only": True}}


def worker_hello(worker_id: str, capabilities: list[str], protocol_version: str = "v1") -> dict[str, Any]:
    if not worker_id or not isinstance(capabilities, list):
        raise ValueError("worker_id and capabilities are required")
    return {"worker_id": worker_id, "protocol_version": protocol_version,
            "capabilities": sorted({str(item) for item in capabilities}), "state": "available"}


@dataclass(slots=True)
class JsonRpcEnvelope:
    method: str
    id: str | int | None = None
    jsonrpc: str = "2.0"
    params: dict[str, Any] = field(default_factory=dict)
    client_id: str | None = None
    auth: dict[str, Any] = field(default_factory=dict)
    scopes: list[str] = field(default_factory=list)
    idempotency_key: str | None = None

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "jsonrpc": self.jsonrpc,
            "id": self.id,
            "method": self.method,
            "params": self.params,
        }
        if self.client_id is not None:
            result["client_id"] = self.client_id
        if self.auth:
            result["auth"] = self.auth
        if self.scopes:
            result["scopes"] = self.scopes
        if self.idempotency_key is not None:
            result["idempotency_key"] = self.idempotency_key
        return result

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "JsonRpcEnvelope":
        if not isinstance(data, dict):
            raise ValueError("request envelope must be an object")
        auth = data.get("auth")
        auth_dict = auth if isinstance(auth, dict) else ({"token": str(auth)} if auth else {})
        return cls(
            method=str(data.get("method") or ""),
            id=data.get("id"),
            jsonrpc=str(data.get("jsonrpc", "2.0")),
            params=dict(data.get("params") or {}) if isinstance(data.get("params"), dict) else {},
            client_id=str(data["client_id"]) if data.get("client_id") is not None else None,
            auth=auth_dict,
            scopes=list(data.get("scopes") or []),
            idempotency_key=str(data["idempotency_key"]) if data.get("idempotency_key") is not None else None,
        )


JsonRpcRequest = JsonRpcEnvelope


@dataclass(slots=True)
class JsonRpcResponse:
    id: str | int | None = None
    jsonrpc: str = "2.0"
    result: Any = None
    error: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        if self.error is not None:
            return {"jsonrpc": self.jsonrpc, "id": self.id, "error": self.error}
        return {"jsonrpc": self.jsonrpc, "id": self.id, "result": self.result}


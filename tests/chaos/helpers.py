"""Shared fixtures, telemetry capture, and zero-orphan assertions for Chaos Lab."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import random
import subprocess
import tempfile
import threading
import time
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Iterator

from engine import route_http
from engine.models import ResolvedItem
from engine.secrets import InMemorySecretBackend, SecretManager
from engine.service import EngineService
from engine.telemetry import LogEvent, telemetry_bus
from tests.e2e.faults import isolated_auditor

_REPO_ROOT = Path(__file__).resolve().parents[2]


class TelemetryCapture:
    """Thread-safe telemetry_bus listener for Chaos scenarios."""

    def __init__(self) -> None:
        self.events: list[LogEvent] = []
        self._lock = threading.Lock()

    def __call__(self, event: LogEvent) -> None:
        with self._lock:
            self.events.append(event)

    def snapshot(self) -> list[LogEvent]:
        with self._lock:
            return list(self.events)

    def has_message(self, fragment: str) -> bool:
        with self._lock:
            return any(fragment in (e.message or "") for e in self.events)

    def __enter__(self) -> "TelemetryCapture":
        telemetry_bus.add_listener(self)
        return self

    def __exit__(self, *_exc: object) -> None:
        telemetry_bus.remove_listener(self)


def deterministic_bytes(size: int, seed: int = 20261219) -> bytes:
    """Generate deterministic non-repeating bytes quickly."""
    return random.Random(seed).randbytes(size)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_split_zip(files: dict[str, bytes], parts: int = 4) -> list[bytes]:
    """Create a real multi-volume .zip.001..N split archive in memory."""
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for rel, content in files.items():
            zf.writestr(rel, content)
    raw = buf.getvalue()
    chunk = (len(raw) + parts - 1) // parts
    return [raw[i * chunk: (i + 1) * chunk] for i in range(parts)]


def wait_until(predicate: Callable[[], Any], timeout: float = 15.0,
               interval: float = 0.05, msg: str = "condition timed out") -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        val = predicate()
        if val:
            return val
        time.sleep(interval)
    raise AssertionError(msg)


def wait_task_states(service: EngineService, task_id: str, states: set[str],
                     timeout: float = 20.0, interval: float = 0.05):
    def _check():
        t = service.store.get(task_id)
        return t if (t is not None and t.state in states) else None

    return wait_until(
        _check, timeout=timeout, interval=interval,
        msg=f"Task {task_id} did not reach {sorted(states)} within {timeout}s "
            f"(last={getattr(service.store.get(task_id), 'state', None)})",
    )


def await_future_settled(fut: Any, timeout: float = 10.0) -> None:
    if fut is None:
        return
    try:
        fut.result(timeout=timeout)
    except Exception:
        pass


def set_direct_resolver(service: EngineService, resolve_fn: Callable[..., Any]) -> None:
    service.resolution_broker.resolve = lambda context, resolver: resolver(context.source_url)  # type: ignore[assignment]
    service.plugins.resolve_chain = resolve_fn  # type: ignore[assignment]


def assert_zero_orphans(dest_dir: Path) -> None:
    """Assert zero leftover .part, .ranges.json, .mossdl-staging/<id>, or .muxing files."""
    dest_dir = Path(dest_dir)
    if not dest_dir.exists():
        return
    orphans: list[str] = []
    orphan_suffixes = (".part", ".part.ranges.json", ".part.ranges.json.tmp", ".ranges.json", ".ranges.json.tmp")
    for path in dest_dir.rglob("*"):
        rel = path.relative_to(dest_dir).as_posix()
        name = path.name
        if name.endswith(orphan_suffixes) or (name.startswith(".") and ".muxing" in name):
            orphans.append(rel)
    staging = dest_dir / ".mossdl-staging"
    if staging.exists():
        for item in staging.rglob("*"):
            orphans.append(item.relative_to(dest_dir).as_posix())
        for sub in staging.iterdir():
            if sub.is_dir():
                orphans.append(sub.relative_to(dest_dir).as_posix())
    if orphans:
        raise AssertionError(f"Orphaned transfer artifacts found under {dest_dir}: {sorted(set(orphans))}")


def _wg_peer_binary() -> Path | None:
    name = "wg-test-peer.exe" if os.name == "nt" else "wg-test-peer"
    for profile in ("release", "debug"):
        cand = _REPO_ROOT / "src-tauri" / "target" / profile / name
        if cand.is_file():
            return cand
    return None


def run_wg_subcase(test: unittest.TestCase, service: EngineService, dest_dir: Path) -> None:
    """Run Scenario 1 WireGuard sub-case when wg-test-peer binary is built."""
    peer_bin = _wg_peer_binary()
    if peer_bin is None:
        return
    peer = subprocess.Popen(
        [str(peer_bin)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        text=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            line = pool.submit(peer.stdout.readline).result(timeout=15.0)
        test.assertTrue(line, "wg-test-peer exited without emitting config")
        saved = service.dispatch("route_save_wireguard", {
            "id": "wg-loop", "region": "Loopback", "conf_text": json.loads(line)["conf"],
        })
        service.dispatch("route_save", {**saved, "healthcheck_url": "http://test.internal/small"})
        service.dispatch("ui_settings_update", {"settings": {"routes": {"activeLocation": "wg-loop"}}})
        test.assertTrue(service.routes.health("wg-loop", force=True)["healthy"])
        wg_sha = sha256_hex(b"hello")
        service.plugins.resolve_chain = lambda url, *_a, **_kw: [ResolvedItem(
            "generic", url, "wg_small.bin", size=5, checksum=f"sha256:{wg_sha}", direct_url=url,
        )]
        t_wg = service.dispatch("add_task", {
            "url": "http://test.internal/small", "destination": str(dest_dir), "display_name": "wg_small.bin",
        })
        service.dispatch("download_task", {"id": t_wg["id"]})
        done_wg = wait_task_states(service, t_wg["id"], {"completed", "failed"}, timeout=20.0)
        test.assertEqual(done_wg.state, "completed", done_wg.error)
        test.assertEqual(done_wg.integrity_state, "verified")
        test.assertEqual((dest_dir / "wg_small.bin").read_bytes(), b"hello")
    finally:
        for pipe in (peer.stdin, peer.stdout):
            try:
                if pipe:
                    pipe.close()
            except OSError:
                pass
        try:
            peer.wait(timeout=5)
        except subprocess.TimeoutExpired:
            peer.kill()
            peer.wait(timeout=5)


@contextlib.contextmanager
def chaos_engine_env(prefix: str = "mossdl_chaos_") -> Iterator[tuple[Path, Path, EngineService, TelemetryCapture]]:
    """Provision an isolated EngineService, destination dir, auditor, and telemetry capture."""
    tmp = tempfile.TemporaryDirectory(prefix=prefix, ignore_cleanup_errors=True)
    workdir = Path(tmp.name)
    dest_dir, data_dir = workdir / "downloads", workdir / "engine"
    dest_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    with isolated_auditor(workdir / "auditor", "127.0.0.1"), TelemetryCapture() as capture:
        service = EngineService(data_dir=data_dir)
        service.secrets = SecretManager(InMemorySecretBackend())
        service.routes.resolve_secret = service.secrets.resolve_operation
        service.dispatch("set_download_directory", {"directory": str(dest_dir)})
        try:
            yield workdir, dest_dir, service, capture
        finally:
            try:
                service.close()
            finally:
                route_http.set_active_route("direct", None)
                route_http.bind_task_route(None)
                tmp.cleanup()

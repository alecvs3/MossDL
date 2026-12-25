"""Gen 2B (Raw-Wire HTTP Framing & Range-Lie Torture) + Gen 2C (Hard OS SIGKILL Crash Recovery).

Tests real `transfer-core.exe` and `EngineService` against:
Gen 2B:
  b1_conflicting_content_length  - RFC 9112 duplicate conflicting Content-Length
  b2_truncated_chunked           - Transfer-Encoding: chunked closed without 0\\r\\n\\r\\n
  b3_range_returns_200_on_resume - Server ignores Range on resume and returns full 200 OK
  b4_shifted_content_range       - Lying 206 Content-Range offset mismatch
  b5_unexpected_gzip_encoding    - Server sends Content-Encoding: gzip on binary download
Gen 2C:
  c1_sigkill_transfer_core       - Hard TerminateProcess on live transfer-core.exe mid-write
  c2_sigkill_engine_mid_wal      - Hard TerminateProcess on child EngineService mid-download/WAL -> reboot -> resume
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import random
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from engine import rust_session
from engine.models import ResolvedItem
from engine.service import EngineService
from tests.chaos.helpers import assert_zero_orphans, chaos_engine_env, set_direct_resolver, wait_task_states
from tests.gauntlet.adv_server import AdvRoute, AdversarialServer
from tests.gauntlet.nemesis import wait_for_active_part
from tests.gauntlet.runner import _configure_service, _ensure_fresh_binaries


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _RawTcpScriptServer:
    """Minimal raw TCP server replying with verbatim wire bytes per connection."""

    def __init__(self, responder) -> None:
        self._responder = responder
        self._stop = threading.Event()
        self._count = 0
        self._lock = threading.Lock()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self._sock.settimeout(0.1)
        self.port = int(self._sock.getsockname()[1])
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self._lock:
                self._count += 1
                n = self._count
            threading.Thread(target=self._handle, args=(conn, n), daemon=True).start()

    def _handle(self, conn: socket.socket, n: int) -> None:
        try:
            conn.settimeout(2.0)
            req = b""
            while b"\r\n\r\n" not in req and len(req) < 16384:
                chunk = conn.recv(4096)
                if not chunk:
                    break
                req += chunk
            raw = self._responder(n, req)
            if raw:
                conn.sendall(raw)
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def close(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2.0)


def run_gen2_wire_and_crash(out_dir: Path) -> dict[str, Any]:
    _ensure_fresh_binaries()
    out_dir.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []

    # --- Gen 2B.1: Conflicting duplicate Content-Length ---
    t0 = time.monotonic()
    body = b"A" * 4096
    raw_cl = (
        b"HTTP/1.1 200 OK\r\n"
        b"Content-Type: application/octet-stream\r\n"
        b"Content-Length: 4096\r\n"
        b"Content-Length: 8192\r\n"
        b"Connection: close\r\n\r\n" + body
    )
    srv = _RawTcpScriptServer(lambda _n, _req: raw_cl)
    try:
        with chaos_engine_env("g2b1_") as (_wd, dest, svc, _cap):
            _configure_service(svc, dest, auto_extract=False, headless=True)
            svc.resources.policy.max_retries = 0
            svc.rust_backend.max_retries = 0
            url = f"{srv.base_url}/smuggle.bin"
            set_direct_resolver(svc, lambda u, *_a, **_kw: [ResolvedItem("generic", u, "smuggle.bin", direct_url=u)])
            tid = svc.dispatch("add_task", {"url": url, "destination": str(dest)})["id"]
            svc.dispatch("download_task", {"id": tid})
            done = wait_task_states(svc, tid, {"completed", "failed"}, timeout=15.0)
            issues = ["SILENTLY_ACCEPTED_CONFLICTING_CL"] if done.state == "completed" else []
            results.append({"name": "b1_conflicting_content_length", "ok": not issues, "elapsed_s": round(time.monotonic() - t0, 2), "state": done.state, "error": done.error, "issues": issues})
    finally:
        srv.close()

    # --- Gen 2B.2: Truncated Transfer-Encoding: chunked (no terminating 0\r\n\r\n) ---
    t0 = time.monotonic()
    chunk_data = random.Random(202).randbytes(4096)
    raw_chunked = (
        b"HTTP/1.1 200 OK\r\n"
        b"Content-Type: application/octet-stream\r\n"
        b"Transfer-Encoding: chunked\r\n"
        b"Connection: close\r\n\r\n"
        + f"{len(chunk_data):x}\r\n".encode("ascii") + chunk_data + b"\r\n"
        # Intentionally omit `0\r\n\r\n` and close!
    )
    srv2 = _RawTcpScriptServer(lambda _n, _req: raw_chunked)
    try:
        with chaos_engine_env("g2b2_") as (_wd, dest, svc, _cap):
            _configure_service(svc, dest, auto_extract=False, headless=True)
            svc.resources.policy.max_retries = 0
            svc.rust_backend.max_retries = 0
            url = f"{srv2.base_url}/trunc_chunked.bin"
            set_direct_resolver(svc, lambda u, *_a, **_kw: [ResolvedItem("generic", u, "trunc_chunked.bin", direct_url=u)])
            tid = svc.dispatch("add_task", {"url": url, "destination": str(dest)})["id"]
            svc.dispatch("download_task", {"id": tid})
            done = wait_task_states(svc, tid, {"completed", "failed"}, timeout=15.0)
            issues = ["SILENTLY_ACCEPTED_TRUNCATED_CHUNKED"] if done.state == "completed" else []
            results.append({"name": "b2_truncated_chunked", "ok": not issues, "elapsed_s": round(time.monotonic() - t0, 2), "state": done.state, "error": done.error, "issues": issues})
    finally:
        srv2.close()

    # --- Gen 2B.3: Server ignores Range on resume and returns full 200 OK ---
    t0 = time.monotonic()
    p3 = random.Random(203).randbytes(3 * 1024 * 1024)
    sha3 = _sha(p3)
    srv3 = AdversarialServer(log_path=out_dir / "b3_server.jsonl")
    try:
        srv3.set_route("/r200.bin", AdvRoute(body=p3, etag='"r200-v1"', accept_ranges=True))
        with chaos_engine_env("g2b3_") as (_wd, dest, svc, _cap):
            _configure_service(svc, dest, auto_extract=False, headless=True)
            url = f"{srv3.base_url}/r200.bin?pipe=trickle(0.08,32768)"
            set_direct_resolver(svc, lambda u, *_a, **_kw: [ResolvedItem("generic", u, "r200.bin", size=len(p3), checksum=f"sha256:{sha3}", direct_url=u)])
            tid = svc.dispatch("add_task", {"url": url, "destination": str(dest)})["id"]
            svc.dispatch("download_task", {"id": tid})
            part = wait_for_active_part(dest, min_bytes=65536, timeout=10.0)
            issues = []
            if part is None:
                issues.append("part_never_created")
            else:
                svc.dispatch("pause_task", {"id": tid})
                wait_task_states(svc, tid, {"paused", "completed", "failed"}, timeout=10.0)
                # Now server ignores Range and sends 200 OK full file from byte 0!
                srv3.set_route("/r200.bin", AdvRoute(body=p3, etag='"r200-v1"', accept_ranges=False))
                svc.dispatch("resume_task", {"id": tid})
                done = wait_task_states(svc, tid, {"completed", "failed"}, timeout=25.0)
                out_f = dest / "r200.bin"
                if done.state != "completed":
                    issues.append(f"failed_on_200_fallback: state={done.state} err={done.error}")
                elif not out_f.is_file() or out_f.stat().st_size != len(p3) or _sha(out_f.read_bytes()) != sha3:
                    issues.append(f"CORRUPT_ON_200_FALLBACK: size={out_f.stat().st_size if out_f.exists() else 0}")
            results.append({"name": "b3_range_returns_200_on_resume", "ok": not issues, "elapsed_s": round(time.monotonic() - t0, 2), "issues": issues})
    finally:
        srv3.close()

    # --- Gen 2B.4: Lying/shifted Content-Range on 206 resume ---
    t0 = time.monotonic()
    p4 = random.Random(204).randbytes(3 * 1024 * 1024)
    sha4 = _sha(p4)
    srv4 = AdversarialServer(log_path=out_dir / "b4_server.jsonl")
    try:
        srv4.set_route("/shift.bin", AdvRoute(body=p4, etag='"sh-v1"', accept_ranges=True))
        with chaos_engine_env("g2b4_") as (_wd, dest, svc, _cap):
            _configure_service(svc, dest, auto_extract=False, headless=True)
            svc.resources.policy.max_retries = 0
            svc.rust_backend.max_retries = 0
            url = f"{srv4.base_url}/shift.bin?pipe=trickle(0.08,32768)|shift_range(512)"
            set_direct_resolver(svc, lambda u, *_a, **_kw: [ResolvedItem("generic", u, "shift.bin", size=len(p4), direct_url=u)])
            tid = svc.dispatch("add_task", {"url": url, "destination": str(dest)})["id"]
            svc.dispatch("download_task", {"id": tid})
            done = wait_task_states(svc, tid, {"completed", "failed"}, timeout=20.0)
            out_f = dest / "shift.bin"
            issues = []
            if done.state == "completed":
                if not out_f.is_file() or _sha(out_f.read_bytes()) != sha4:
                    issues.append("SILENTLY_SAVED_SHIFTED_RANGE_BYTES")
            results.append({"name": "b4_shifted_content_range", "ok": not issues, "elapsed_s": round(time.monotonic() - t0, 2), "state": done.state, "error": done.error, "issues": issues})
    finally:
        srv4.close()

    # --- Gen 2B.5: Unexpected Content-Encoding: gzip on binary download ---
    t0 = time.monotonic()
    plain = random.Random(205).randbytes(65536)
    gz = gzip.compress(plain)
    srv5 = AdversarialServer(log_path=out_dir / "b5_server.jsonl")
    try:
        srv5.set_route("/encoded.bin", AdvRoute(body=gz, headers={"Content-Encoding": "gzip"}, accept_ranges=False))
        with chaos_engine_env("g2b5_") as (_wd, dest, svc, _cap):
            _configure_service(svc, dest, auto_extract=False, headless=True)
            svc.resources.policy.max_retries = 0
            svc.rust_backend.max_retries = 0
            url = f"{srv5.base_url}/encoded.bin"
            set_direct_resolver(svc, lambda u, *_a, **_kw: [ResolvedItem("generic", u, "encoded.bin", direct_url=u)])
            tid = svc.dispatch("add_task", {"url": url, "destination": str(dest)})["id"]
            svc.dispatch("download_task", {"id": tid})
            done = wait_task_states(svc, tid, {"completed", "failed"}, timeout=15.0)
            out_f = dest / "encoded.bin"
            issues = []
            if done.state == "completed" and out_f.is_file():
                got = out_f.read_bytes()
                if got != plain:
                    issues.append(f"SAVED_RAW_GZIP_AS_BIN: len={len(got)} magic={got[:2]!r}")
            results.append({"name": "b5_unexpected_gzip_encoding", "ok": not issues, "elapsed_s": round(time.monotonic() - t0, 2), "state": done.state, "error": done.error, "issues": issues})
    finally:
        srv5.close()

    # --- Gen 2C.1: Hard SIGKILL / TerminateProcess on live transfer-core.exe mid-write ---
    t0 = time.monotonic()
    p6 = random.Random(301).randbytes(4 * 1024 * 1024)
    sha6 = _sha(p6)
    srv6 = AdversarialServer(log_path=out_dir / "c1_server.jsonl")
    try:
        srv6.set_route("/killcore.bin", AdvRoute(body=p6, etag='"kc-v1"', accept_ranges=True))
        with chaos_engine_env("g2c1_") as (_wd, dest, svc, _cap):
            _configure_service(svc, dest, auto_extract=False, headless=True)
            url = f"{srv6.base_url}/killcore.bin?pipe=trickle(0.08,32768)"
            set_direct_resolver(svc, lambda u, *_a, **_kw: [ResolvedItem("generic", u, "killcore.bin", size=len(p6), checksum=f"sha256:{sha6}", direct_url=u)])
            tid = svc.dispatch("add_task", {"url": url, "destination": str(dest)})["id"]
            svc.dispatch("download_task", {"id": tid})
            part = wait_for_active_part(dest, min_bytes=65536, timeout=10.0)
            issues = []
            if part is None:
                issues.append("part_never_created")
            else:
                sess = rust_session.session()
                proc = getattr(sess, "_process", None)
                if proc is not None and proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)
                # Remove trickle after crash so recovery finishes fast
                srv6.set_route("/killcore.bin", AdvRoute(body=p6, etag='"kc-v1"', accept_ranges=True))
                done = wait_task_states(svc, tid, {"completed", "failed"}, timeout=25.0)
                if done.state != "completed":
                    issues.append(f"did_not_recover_after_core_sigkill: state={done.state} err={done.error}")
                else:
                    out_f = dest / "killcore.bin"
                    if not out_f.is_file() or _sha(out_f.read_bytes()) != sha6:
                        issues.append("sha_mismatch_after_core_sigkill")
                    try:
                        assert_zero_orphans(dest)
                    except AssertionError as exc:
                        issues.append(str(exc))
            results.append({"name": "c1_sigkill_transfer_core", "ok": not issues, "elapsed_s": round(time.monotonic() - t0, 2), "issues": issues})
    finally:
        srv6.close()

    # --- Gen 2C.2: Hard TerminateProcess on child EngineService mid-download & WAL -> reboot -> resume ---
    t0 = time.monotonic()
    p7 = random.Random(302).randbytes(4 * 1024 * 1024)
    sha7 = _sha(p7)
    srv7 = AdversarialServer(log_path=out_dir / "c2_server.jsonl")
    try:
        srv7.set_route("/killeng.bin", AdvRoute(body=p7, etag='"ke-v1"', accept_ranges=True))
        with tempfile.TemporaryDirectory(prefix="g2c2_", ignore_cleanup_errors=True) as td:
            work = Path(td)
            data_dir, dest = work / "engine", work / "downloads"
            data_dir.mkdir(); dest.mkdir()
            url = f"{srv7.base_url}/killeng.bin?pipe=trickle(0.08,32768)"
            child_code = f"""
import time
from pathlib import Path
from engine.service import EngineService
from engine.secrets import InMemorySecretBackend, SecretManager
svc = EngineService(data_dir=Path({str(data_dir)!r}))
svc.secrets = SecretManager(InMemorySecretBackend())
svc.dispatch("set_download_directory", {{"directory": {str(dest)!r}}})
tid = svc.dispatch("add_task", {{"url": {url!r}, "destination": {str(dest)!r}}})["id"]
print("TID=" + tid, flush=True)
svc.dispatch("download_task", {{"id": tid}})
time.sleep(30)
"""
            child = subprocess.Popen(
                [sys.executable, "-c", child_code],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                env={**os.environ},
            )
            issues = []
            tid = ""
            try:
                assert child.stdout is not None
                line = child.stdout.readline().strip()
                if line.startswith("TID="):
                    tid = line.split("=", 1)[1]
                part = wait_for_active_part(dest, min_bytes=65536, timeout=12.0)
                if part is None:
                    issues.append("child_part_never_created")
                # Hard OS TerminateProcess (no graceful shutdown!)
                child.kill()
                child.wait(timeout=5)
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)

            # Verify SQLite integrity after abrupt process death
            db_path = data_dir / "downloads.sqlite3"
            conn = sqlite3.connect(str(db_path))
            try:
                ic = conn.execute("PRAGMA integrity_check").fetchone()[0]
                if ic != "ok":
                    issues.append(f"sqlite_corrupt_after_kill:{ic}")
            finally:
                conn.close()

            # Reboot a brand-new EngineService on the crash-interrupted data_dir!
            srv7.set_route("/killeng.bin", AdvRoute(body=p7, etag='"ke-v1"', accept_ranges=True))
            svc2 = EngineService(data_dir=data_dir)
            try:
                _configure_service(svc2, dest, auto_extract=False, headless=True)
                rec = svc2.store.get(tid) if tid else None
                if rec is None:
                    issues.append("task_lost_after_engine_kill")
                else:
                    if rec.state == "downloading":
                        issues.append("task_stuck_in_downloading_after_boot_recovery")
                    svc2.dispatch("resume_task", {"id": tid})
                    done = wait_task_states(svc2, tid, {"completed", "failed"}, timeout=25.0)
                    out_f = dest / "killeng.bin"
                    if done.state != "completed":
                        issues.append(f"resume_after_kill_failed: state={done.state} err={done.error}")
                    elif not out_f.is_file() or _sha(out_f.read_bytes()) != sha7:
                        issues.append("sha_mismatch_after_engine_kill_resume")
                    else:
                        try:
                            assert_zero_orphans(dest)
                        except AssertionError as exc:
                            issues.append(str(exc))
            finally:
                svc2.close()
            results.append({"name": "c2_sigkill_engine_mid_wal_and_reboot", "ok": not issues, "elapsed_s": round(time.monotonic() - t0, 2), "issues": issues})
    finally:
        srv7.close()

    rep = {"passed": sum(1 for r in results if r["ok"]), "total": len(results), "results": results}
    (out_dir / "gen2bc_wire_crash.json").write_text(json.dumps(rep, indent=2), encoding="utf-8")
    return rep


if __name__ == "__main__":
    report = run_gen2_wire_and_crash(Path("scratch/gauntlet/gen2_run1"))
    for r in report["results"]:
        print(f"[{'PASS' if r['ok'] else 'FAIL'}] {r['name']} ({r['elapsed_s']}s) state={r.get('state')} issues={r['issues']} err={r.get('error')}")
    print(f"\nGen 2B+2C Wire & Hard-Kill: {report['passed']}/{report['total']} passed")
    raise SystemExit(0 if report["passed"] == report["total"] else 1)

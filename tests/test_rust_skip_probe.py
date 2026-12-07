from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine import rust_session
from engine.models import ResolvedItem
from engine.rust_backend import RustTransferBackend
from engine.rust_session import find_transfer_core

_RANGE_RE = re.compile(r"^bytes=(\d+)-(\d*)$")


def _find_core_binary() -> Path:
    configured = os.environ.get("TRANSFER_CORE_PATH")
    if configured:
        path = Path(configured)
        if path.is_file():
            return path
    name = "transfer-core.exe" if os.name == "nt" else "transfer-core"
    root = Path(__file__).resolve().parents[1]
    candidates = [
        root / "src-tauri" / "target" / "debug" / name,
        root / "src-tauri" / "target" / "release" / name,
    ]
    existing = [p for p in candidates if p.is_file()]
    if existing:
        return max(existing, key=lambda p: p.stat().st_mtime)
    binary = find_transfer_core()
    if binary is None:
        raise unittest.SkipTest("transfer-core binary not built")
    return binary


def _make_payload(size: int, seed: int = 0) -> bytes:
    block = bytes(((i * 31 + seed * 17 + 7) & 0xFF) for i in range(4096))
    reps = (size + len(block) - 1) // len(block)
    return (block * reps)[:size]


class _RangeTestServer:
    def __init__(self, routes: dict[str, tuple[str, bytes]]) -> None:
        self.routes = routes
        self.requests: list[dict[str, str | None]] = []
        self._lock = threading.Lock()
        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_HEAD(self) -> None:
                with server_ref._lock:
                    server_ref.requests.append(
                        {"method": "HEAD", "path": self.path, "range": self.headers.get("Range")}
                    )
                self.send_response(405)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_GET(self) -> None:
                range_header = self.headers.get("Range")
                with server_ref._lock:
                    server_ref.requests.append(
                        {"method": "GET", "path": self.path, "range": range_header}
                    )
                entry = server_ref.routes.get(self.path)
                if entry is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                mode, body = entry
                total = len(body)

                if mode == "ignore_range" or not range_header:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(total))
                    if mode != "ignore_range":
                        self.send_header("Accept-Ranges", "bytes")
                    self.end_headers()
                    self.wfile.write(body)
                    return

                match = _RANGE_RE.match(range_header.strip())
                if not match:
                    self.send_response(400)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

                start = int(match.group(1))
                end = int(match.group(2)) if match.group(2) else total - 1
                if start >= total or end < start:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{total}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

                end = min(end, total - 1)
                chunk = body[start : end + 1]
                self.send_response(206)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                self.send_header("Content-Length", str(len(chunk)))
                self.end_headers()
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.port}{path}"

    def snapshot_requests(self) -> list[dict[str, str | None]]:
        with self._lock:
            return list(self.requests)

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)


def _run_core_download(params: dict[str, Any]) -> tuple[dict[str, Any], str]:
    binary = _find_core_binary()
    request = {"jsonrpc": "2.0", "id": 1, "method": "download", "params": params}
    proc = subprocess.run(
        [str(binary)],
        input=json.dumps(request) + "\n",
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"transfer-core failed (rc={proc.returncode}): {proc.stderr}"
    responses = [
        json.loads(line)
        for line in proc.stdout.splitlines()
        if line.strip() and '"id":1' in line.replace(" ", "")
    ]
    assert responses, f"no RPC response in stdout={proc.stdout!r}, stderr={proc.stderr!r}"
    return responses[-1], proc.stderr


def _parse_telemetry_events(stderr: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in stderr.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict) and "event" in parsed:
            events.append(parsed)
    return events


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class TestRustSkipProbe(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        payload_4m = _make_payload(4 * 1024 * 1024, seed=1)
        payload_3m = _make_payload(3 * 1024 * 1024, seed=2)
        payload_5m = _make_payload(5 * 1024 * 1024, seed=3)
        self.payloads = {"normal": payload_4m, "smaller": payload_3m, "larger": payload_5m}
        self.server = _RangeTestServer(
            {
                "/normal.bin": ("range", payload_4m),
                "/ignore-range.bin": ("ignore_range", payload_4m),
                "/smaller.bin": ("range", payload_3m),
                "/larger.bin": ("range", payload_5m),
            }
        )

    def tearDown(self) -> None:
        self.server.close()
        self._tmp.cleanup()

    def test_skip_probe_fast_start_skips_probe_and_matches_sha256(self) -> None:
        expected = self.payloads["normal"]
        response, stderr = _run_core_download(
            {
                "url": self.server.url("/normal.bin"),
                "root": str(self.tmp_path),
                "relative_path": "normal.bin",
                "size": len(expected),
                "known_size": len(expected),
                "known_accept_ranges": True,
                "max_segments": 4,
                "min_segment_size": 512 * 1024,
                "transfer_id": "t-skip-ok",
            }
        )
        self.assertIsNone(response.get("error"), response)
        out_path = Path(response["result"]["path"])
        self.assertTrue(out_path.is_file())
        data = out_path.read_bytes()
        self.assertEqual(len(data), len(expected))
        self.assertEqual(_sha256(data), _sha256(expected))

        reqs = self.server.snapshot_requests()
        self.assertTrue(all(r["method"] == "GET" for r in reqs))
        self.assertTrue(all(r["range"] != "bytes=0-" for r in reqs), f"unexpected probe request: {reqs}")
        self.assertEqual(len(reqs), 4, f"expected 4 bounded range requests with 0 probe, got {reqs}")
        self.assertTrue(any(r["range"] and r["range"].startswith("bytes=0-") and not r["range"].endswith("-") for r in reqs))

        events = _parse_telemetry_events(stderr)
        self.assertTrue(any(e.get("event") == "skip_probe_used" for e in events), stderr)
        self.assertNotIn("[SKIP_PROBE_FALLBACK]", stderr)

    def test_skip_probe_disqualified_without_known_metadata(self) -> None:
        expected = self.payloads["normal"]
        response, stderr = _run_core_download(
            {
                "url": self.server.url("/normal.bin"),
                "root": str(self.tmp_path),
                "relative_path": "probed.bin",
                "max_segments": 4,
                "min_segment_size": 512 * 1024,
                "transfer_id": "t-no-known",
            }
        )
        self.assertIsNone(response.get("error"), response)
        data = Path(response["result"]["path"]).read_bytes()
        self.assertEqual(_sha256(data), _sha256(expected))

        reqs = self.server.snapshot_requests()
        self.assertEqual(reqs[0]["range"], "bytes=0-", f"expected initial probe request, got {reqs}")
        events = _parse_telemetry_events(stderr)
        disq = [e for e in events if e.get("event") == "skip_probe_disqualified"]
        self.assertTrue(disq and disq[0]["details"]["reason"] == "missing_known_size", stderr)

    def test_skip_probe_fallback_when_server_ignores_range(self) -> None:
        expected = self.payloads["normal"]
        response, stderr = _run_core_download(
            {
                "url": self.server.url("/ignore-range.bin"),
                "root": str(self.tmp_path),
                "relative_path": "ignore-range.bin",
                "size": len(expected),
                "known_size": len(expected),
                "known_accept_ranges": True,
                "max_segments": 4,
                "min_segment_size": 512 * 1024,
                "transfer_id": "t-fallback-200",
            }
        )
        self.assertIsNone(response.get("error"), response)
        data = Path(response["result"]["path"]).read_bytes()
        self.assertEqual(len(data), len(expected))
        self.assertEqual(_sha256(data), _sha256(expected))

        self.assertIn("[SKIP_PROBE_FALLBACK]", stderr)
        events = _parse_telemetry_events(stderr)
        self.assertTrue(any(e.get("event") == "skip_probe_used" for e in events), stderr)
        self.assertTrue(any(e.get("event") == "skip_probe_fallback" for e in events), stderr)

    def test_skip_probe_fallback_on_mismatched_content_range_total(self) -> None:
        cases = [
            ("/smaller.bin", "smaller", 4 * 1024 * 1024),
            ("/larger.bin", "larger", 3 * 1024 * 1024),
        ]
        for route, payload_key, bogus_known_size in cases:
            with self.subTest(route=route):
                expected = self.payloads[payload_key]
                response, stderr = _run_core_download(
                    {
                        "url": self.server.url(route),
                        "root": str(self.tmp_path),
                        "relative_path": f"{payload_key}.bin",
                        "size": bogus_known_size,
                        "known_size": bogus_known_size,
                        "known_accept_ranges": True,
                        "max_segments": 4,
                        "min_segment_size": 512 * 1024,
                        "transfer_id": f"t-fallback-{payload_key}",
                    }
                )
                self.assertIsNone(response.get("error"), response)
                result = response["result"]
                self.assertEqual(result["bytes"], len(expected))
                data = Path(result["path"]).read_bytes()
                self.assertEqual(len(data), len(expected))
                self.assertEqual(_sha256(data), _sha256(expected))
                self.assertIn("[SKIP_PROBE_FALLBACK]", stderr)
                events = _parse_telemetry_events(stderr)
                self.assertTrue(any(e.get("event") == "skip_probe_fallback" for e in events), stderr)

    def test_rust_backend_passes_known_probe_metadata(self) -> None:
        binary = _find_core_binary()
        expected = self.payloads["normal"]
        with patch.dict(os.environ, {"TRANSFER_CORE_PATH": str(binary)}), patch.object(
            rust_session, "_CORE_PATH_CACHE", None
        ):
            rust_session.session().close()
            item = ResolvedItem(
                provider="direct",
                source_url=self.server.url("/normal.bin"),
                display_name="backend-skip.bin",
                relative_path="backend-skip.bin",
                size=len(expected),
                direct_url=self.server.url("/normal.bin"),
                metadata={"accept_ranges": True},
            )
            self.assertEqual(RustTransferBackend._known_probe_metadata(item), (len(expected), True))

            try:
                backend = RustTransferBackend(max_segments=4, min_segment_size=512 * 1024)
                out_path = backend.download(item, self.tmp_path)
                data = out_path.read_bytes()
                self.assertEqual(len(data), len(expected))
                self.assertEqual(_sha256(data), _sha256(expected))

                reqs = self.server.snapshot_requests()
                self.assertTrue(all(r["range"] != "bytes=0-" for r in reqs), f"unexpected probe request: {reqs}")
                self.assertEqual(len(reqs), 4)
            finally:
                rust_session.session().close()


if __name__ == "__main__":
    unittest.main()

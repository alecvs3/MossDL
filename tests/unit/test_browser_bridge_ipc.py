from __future__ import annotations

import json
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from engine.browser_bridge import (
    BRIDGE_INFO_FILENAME,
    PROTOCOL_VERSION,
    BrowserBridgeServer,
    read_message,
    write_message,
)
from engine.service import EngineService

ROOT = Path(__file__).resolve().parents[2]


def _encode_frame(obj: dict) -> bytes:
    raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
    return struct.pack("<I", len(raw)) + raw


def _decode_frames(data: bytes) -> list[dict]:
    out: list[dict] = []
    offset = 0
    while offset < len(data):
        (length,) = struct.unpack_from("<I", data, offset)
        offset += 4
        out.append(json.loads(data[offset : offset + length].decode("utf-8")))
        offset += length
    return out


def _find_native_host_bin() -> Path | None:
    name = "mossdl-native-host.exe" if sys.platform == "win32" else "mossdl-native-host"
    for candidate in (
        ROOT / "src-tauri" / "target" / "release" / name,
        ROOT / "src-tauri" / "target" / "debug" / name,
        ROOT / "src-tauri" / "resources" / "native-host" / name,
    ):
        if candidate.is_file():
            return candidate
    return None


class TestBrowserBridgeIpc(unittest.TestCase):
    def test_bridge_auth_and_protocol_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            svc = EngineService(data_dir)
            bridge = BrowserBridgeServer(data_dir, svc.dispatch)
            try:
                port = bridge.start()
                self.assertGreater(port, 0)
                info = json.loads((data_dir / BRIDGE_INFO_FILENAME).read_text(encoding="utf-8"))
                self.assertEqual(info["port"], port)
                self.assertEqual(info["token"], bridge.token)

                # Bad token must be rejected.
                with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
                    rf, wf = sock.makefile("rb"), sock.makefile("wb")
                    try:
                        write_message(wf, {"auth": "wrong-token"})
                        reply = read_message(rf)
                        self.assertEqual(reply, {"ok": False, "code": "unauthorized"})
                    finally:
                        rf.close()
                        wf.close()

                # Valid token allows browser-capture/1 handshake and status.
                with socket.create_connection(("127.0.0.1", port), timeout=2.0) as sock:
                    rf, wf = sock.makefile("rb"), sock.makefile("wb")
                    try:
                        write_message(wf, {"auth": info["token"]})
                        self.assertEqual(read_message(rf), {"ok": True})
                        write_message(wf, {
                            "version": PROTOCOL_VERSION,
                            "type": "hello",
                            "request_id": "req-hello-1",
                            "origin": {"extension_origin": "chrome-extension://test"},
                            "capabilities": ["candidate-batches"],
                        })
                        ack = read_message(rf)
                        self.assertIsNotNone(ack)
                        self.assertEqual(ack["type"], "hello_ack")
                        self.assertEqual(ack["request_id"], "req-hello-1")
                    finally:
                        rf.close()
                        wf.close()
            finally:
                bridge.close()
                svc.close()
            self.assertFalse((data_dir / BRIDGE_INFO_FILENAME).exists())

    def test_rust_native_host_shim_live_and_offline(self) -> None:
        shim = _find_native_host_bin()
        if shim is None:
            self.skipTest("mossdl-native-host binary not built yet")

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            # 1) Offline path (--no-fallback): returns structured engine_offline error.
            offline_req = _encode_frame({
                "version": PROTOCOL_VERSION,
                "type": "hello",
                "request_id": "req-offline",
                "origin": {"extension_origin": "chrome-extension://test"},
            })
            proc = subprocess.run(
                [str(shim), "--data-dir", str(data_dir), "--no-fallback"],
                input=offline_req,
                capture_output=True,
                timeout=5,
                check=True,
            )
            replies = _decode_frames(proc.stdout)
            self.assertEqual(len(replies), 1)
            self.assertEqual(replies[0]["type"], "error")
            self.assertEqual(replies[0]["code"], "engine_offline")
            self.assertEqual(replies[0]["request_id"], "req-offline")

            # 2) Connected path: forwards hello + status to live BrowserBridgeServer.
            svc = EngineService(data_dir)
            bridge = BrowserBridgeServer(data_dir, svc.dispatch)
            try:
                bridge.start()
                stdin_bytes = _encode_frame({
                    "version": PROTOCOL_VERSION,
                    "type": "hello",
                    "request_id": "req-live-1",
                    "origin": {"extension_origin": "chrome-extension://test"},
                    "capabilities": ["candidate-batches"],
                }) + _encode_frame({
                    "version": PROTOCOL_VERSION,
                    "type": "status",
                    "request_id": "req-live-2",
                })
                t0 = time.perf_counter()
                proc = subprocess.run(
                    [str(shim), "--data-dir", str(data_dir), "--no-fallback"],
                    input=stdin_bytes,
                    capture_output=True,
                    timeout=5,
                    check=True,
                )
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                replies = _decode_frames(proc.stdout)
                self.assertEqual(len(replies), 2)
                self.assertEqual(replies[0]["type"], "hello_ack")
                self.assertEqual(replies[0]["request_id"], "req-live-1")
                self.assertEqual(replies[1]["type"], "status_ack")
                self.assertEqual(replies[1]["request_id"], "req-live-2")
                self.assertLess(elapsed_ms, 1000.0)
            finally:
                bridge.close()
                svc.close()

    def test_browser_bridge_handle_rpc_session_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            svc = EngineService(tmp)
            try:
                resp = svc.dispatch("browser_bridge_handle", {
                    "connection_id": "rs-bridge-test-1",
                    "hello": {
                        "version": PROTOCOL_VERSION,
                        "type": "hello",
                        "request_id": "req-hello",
                        "origin": {"extension_origin": "moz-extension://abc", "page_origin": ""},
                        "capabilities": ["candidate-batches"],
                    },
                    "message": {
                        "version": PROTOCOL_VERSION,
                        "type": "status",
                        "request_id": "req-status",
                        "params": {},
                    },
                })
                self.assertEqual(resp["type"], "status_ack")
                self.assertEqual(resp["request_id"], "req-status")
                self.assertIn("rs-bridge-test-1", svc._browser_bridge_sessions)

                closed = svc.dispatch("browser_bridge_handle", {
                    "connection_id": "rs-bridge-test-1",
                    "close": True,
                })
                self.assertTrue(closed["closed"])
                self.assertNotIn("rs-bridge-test-1", svc._browser_bridge_sessions)
            finally:
                svc.close()


if __name__ == "__main__":
    unittest.main()

"""Authenticated, redacted loopback collector for optional extension debug logs."""

from __future__ import annotations

import hmac
import json
import secrets
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = Path(__file__).resolve().parent
for p in (str(ROOT), str(SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import dev_logs  # noqa: E402
from engine.telemetry import redact_telemetry_data, redact_text_secrets  # noqa: E402

MAX_BODY_BYTES = 256 * 1024
ALLOWED_ORIGIN_PREFIXES = ("chrome-extension://", "moz-extension://")
LOG_FILE = dev_logs.resolve_logs_dir() / "extension_live.jsonl"
COLLECTOR_TOKEN = secrets.token_hex(24)


def _allowed_origin(origin: str) -> str | None:
    if origin and origin.startswith(ALLOWED_ORIGIN_PREFIXES):
        return origin
    return None


class LogHandler(BaseHTTPRequestHandler):
    def _send_cors(self) -> None:
        allowed = _allowed_origin(self.headers.get("Origin", ""))
        if allowed:
            self.send_header("Access-Control-Allow-Origin", allowed)
            self.send_header("Vary", "Origin")

    def do_OPTIONS(self):
        self.send_response(204)
        self._send_cors()
        self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.end_headers()

    def do_POST(self):
        auth = self.headers.get("Authorization", "")
        token = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
        if not hmac.compare_digest(token, COLLECTOR_TOKEN):
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":"unauthorized"}\n')
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            content_length = -1
        if content_length < 0 or content_length > MAX_BODY_BYTES:
            self.send_response(413)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":"payload_too_large"}\n')
            return

        raw = self.rfile.read(content_length).decode("utf-8", errors="replace")
        try:
            payload = redact_telemetry_data(json.loads(raw))
        except json.JSONDecodeError:
            payload = {"raw": redact_text_secrets(raw)}

        entry = json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "payload": payload}, separators=(",", ":"))
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(entry + "\n")
            f.flush()
        print(entry, flush=True)

        self.send_response(200)
        self._send_cors()
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"status":"ok"}\n')

    def log_message(self, format, *args):
        pass


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8788
    server = HTTPServer(("127.0.0.1", port), LogHandler)
    print(f"Extension log collector running on http://127.0.0.1:{port}", flush=True)
    print(f"Bearer token: {COLLECTOR_TOKEN}", flush=True)
    print(f"Writing logs to {LOG_FILE}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()

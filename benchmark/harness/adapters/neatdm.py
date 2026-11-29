"""Neat Download Manager adapter via its browser-extension WebSocket.

Facts (NDM 1.4.24, freeware, closed source, neatdownloadmanager.com):
  * No documented command line for adding downloads.
  * The extension talks to ws://127.0.0.1:10007/download, sub-protocol
    ``neatextension.v1``, one CRLF-separated text message per download
    (field map from github.com/007ayong/Downlink
    docs/downloader-communication-params.md). Verified here: ``1:GET``,
    ``2:<url>``, ``6:normal``, ``4:<name>``, ``7:<size>`` starts the download
    at once, no dialog, and the ``4:`` name is honoured.
  * NDM takes ONE request per connection and silently drops requests that
    arrive within roughly a second of the previous one (probe: 3 of 10
    back-to-back arrived; 6 of 6 with a 1 s gap). So every request is
    confirmed by its row appearing in %APPDATA%\\NeatDM\\NeatDB.db and re-sent
    if missing. That intake limit is part of NDM's submission time.
  * Settings are read live from HKCU\\Software\\NeatDM (strings in NeatDM.exe):
    DownloadDirectory (REG_SZ, trailing backslash), CompletionDialog,
    MaxConnections, ConnectionsAtOnce, TempDirectory. Default per-download
    connections is 8 (download log: "MaxAllowedConnection = 8").
  * Parts are written to %APPDATA%\\NeatDM\\<id>\\seg.x0..x7 (+ segments.bin)
    and assembled into the destination at the end, so the final name only
    appears in dest when complete; no TEMP_SUFFIXES entry is needed. Set
    TempDirectory on the destination volume or the final copy is timed.

TODO(user): start NDM before the run; record its version (``--opt
neatdm.version=1.4.24``); pass ``--opt neatdm.confirmed=1``. Under
"equalized" the adapter writes MaxConnections/ConnectionsAtOnce, but whether
NDM honours them mid-session is UNVERIFIED -- check the per-download
LogFile.txt ("MaxAllowedConnection = N").
"""

from __future__ import annotations

import base64
import os
import socket
import sqlite3
import struct
import time
import winreg
from pathlib import Path

from .base import Adapter, Job, Unavailable

WS_HOST, WS_PORT, WS_PATH, WS_PROTOCOL = "127.0.0.1", 10007, "/download", "neatextension.v1"
REG_KEY = r"Software\NeatDM"
DB_PATH = Path(os.path.expandvars(r"%APPDATA%\NeatDM\NeatDB.db"))
ACCEPT_WAIT_S = 0.3   # an accepted request's row appears in ~40 ms
MAX_SENDS = 30


def _frame(opcode: int, payload: bytes) -> bytes:
    mask = os.urandom(4)
    size = len(payload)
    if size < 126:
        head = struct.pack("!BB", 0x80 | opcode, 0x80 | size)
    elif size < 1 << 16:
        head = struct.pack("!BBH", 0x80 | opcode, 0x80 | 126, size)
    else:
        head = struct.pack("!BBQ", 0x80 | opcode, 0x80 | 127, size)
    return head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))


def _ws_send_text(text: str, timeout: float = 5.0) -> None:
    """Open a WebSocket, send one text frame and a close frame. Raises on handshake failure."""
    key = base64.b64encode(os.urandom(16)).decode()
    with socket.create_connection((WS_HOST, WS_PORT), timeout=timeout) as sock:
        sock.sendall((f"GET {WS_PATH} HTTP/1.1\r\nHost: {WS_HOST}:{WS_PORT}\r\nUpgrade: websocket\r\n"
                      f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                      f"Sec-WebSocket-Protocol: {WS_PROTOCOL}\r\n\r\n").encode())
        reply = b""
        while b"\r\n\r\n" not in reply:
            chunk = sock.recv(4096)
            if not chunk:
                break
            reply += chunk
        status = reply.split(b"\r\n", 1)[0]
        if b" 101 " not in status:
            raise RuntimeError(f"NDM WebSocket handshake failed: {status!r}")
        sock.sendall(_frame(0x1, text.encode()) + _frame(0x8, struct.pack("!H", 1000)))


def _rows(names: list[str], after_id: int = 0) -> dict[str, tuple[int, str, str]]:
    """filename -> (id, status, errortext) of NDM's newest row per name with id > after_id."""
    if not DB_PATH.is_file() or not names:
        return {}
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=2)
    try:
        marks = ",".join("?" * len(names))
        rows = con.execute(f"SELECT id, filename, status, errortext FROM downloads WHERE id > ? AND filename IN ({marks})"
                           " ORDER BY id", [after_id, *names]).fetchall()
    finally:
        con.close()
    return {name: (rid, status or "", err or "") for rid, name, status, err in rows}


def _max_id() -> int:
    if not DB_PATH.is_file():
        return 0
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=2)
    try:
        return int(con.execute("SELECT COALESCE(MAX(id), 0) FROM downloads").fetchone()[0])
    finally:
        con.close()


def _set(name: str, value, kind=winreg.REG_DWORD) -> None:
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, REG_KEY) as key:
        winreg.SetValueEx(key, name, 0, kind, value)


class NeatDMAdapter(Adapter):
    name = "neatdm"
    display_name = "Neat Download Manager"
    automation = "api"
    process_names = ["NeatDM.exe"]

    def __init__(self, options: dict | None = None) -> None:
        super().__init__(options)
        self.names: list[str] = []
        self.resends = 0
        self.first_id = 0  # rows with id > first_id belong to the current trial

    def check(self) -> None:
        try:
            socket.create_connection((WS_HOST, WS_PORT), timeout=2).close()
        except OSError as exc:
            raise Unavailable(f"NDM extension socket {WS_HOST}:{WS_PORT} not listening; start NDM ({exc})") from exc

    def version(self) -> str | None:
        return self.options.get("version", "TODO: record NDM version from About")

    def unsupported_reason(self, job: Job) -> str | None:
        if job.kind == "hls":
            return "NDM captures HLS only through its browser extension's media sniffer; not driveable here"
        return None

    def applied_settings(self, job: Job) -> dict:
        equalized = job.policy == "equalized"
        return {"connections_per_download": job.connections if equalized else 8,
                "downloads_at_once": job.max_concurrent if equalized else "default",
                "submission": "extension-websocket, ~1 request/s intake (db-confirmed)",
                "resends": self.resends,
                "confirmed_by": "--opt confirmed (not verified)" if self.options.get("confirmed") else "UNCONFIRMED"}

    def prepare(self, job: Job) -> None:
        job.dest.mkdir(parents=True, exist_ok=True)
        _set("DownloadDirectory", str(job.dest).rstrip("\\") + "\\", winreg.REG_SZ)
        _set("CompletionDialog", 0)
        if job.policy == "equalized" and job.connections:
            _set("MaxConnections", int(job.connections))
        if job.policy == "equalized" and job.max_concurrent:
            _set("ConnectionsAtOnce", int(job.max_concurrent))

    def start(self, job: Job) -> None:
        self.names = [spec.name for spec in job.files]
        self.resends = 0
        self.first_id = _max_id()
        for spec in job.files:
            lines = ["1:GET", f"2:{spec.url}", "6:normal", f"4:{spec.name}"]
            if spec.size:
                lines.append(f"7:{spec.size}")
            for attempt in range(MAX_SENDS):
                _ws_send_text("\r\n".join(lines) + "\r\n")
                if self._accepted(spec.name):
                    break
                self.resends += 1
                print(f"[neatdm] request for {spec.name} dropped by NDM (send {attempt + 1}); re-sending", flush=True)
            else:
                raise RuntimeError(f"NDM dropped {spec.name} {MAX_SENDS} times")

    def _accepted(self, name: str) -> bool:
        deadline = time.time() + ACCEPT_WAIT_S
        while time.time() < deadline:
            if name in _rows([name], self.first_id):
                return True
            time.sleep(0.02)
        return False

    def poll(self) -> dict | None:
        rows = _rows(self.names, self.first_id)
        failed = [f"{name}: {err}" for name, (_, status, err) in rows.items() if err and status != "Complete"]
        if failed:
            return {"failed": "; ".join(failed)[:800]}
        return {"done": all(rows.get(name, (0, ""))[1] == "Complete" for name in self.names)}

    def relaunch(self, job: Job) -> None:
        print("[neatdm] Relaunch NDM and resume the unfinished download(s).", flush=True)

    def cleanup(self) -> None:
        print("[neatdm] Remove finished downloads from NDM's list before the next trial.", flush=True)

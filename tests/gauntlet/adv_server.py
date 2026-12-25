"""Adversarial HTTP/1.1 + raw-wire server and byte-budget TCP proxy for MossDL Gauntlet.

Borrows concrete patterns from:
- WPT wptserve: composable `?pipe=...` DSL, write-once/read-once Stash, `.asis` raw wire, Range rewriter
- curl sws.c / mod_curltest / MitmServer / TimedReplies: forced 20B TCP slicing, die_after,
  sliding-window 429 penalty, byte-budget TCP blackhole relay, retry gap recording
- FDB SimClogging: swizzle stalls on concurrent connections
"""

from __future__ import annotations

import http.server
import json
import re
import socket
import struct
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable


def _send_tcp_rst(sock: socket.socket) -> None:
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


class WriteOnceStash:
    """WPT-style write-once, read-once state store preventing cross-test leakage."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data: dict[tuple[str, str], Any] = {}

    def put(self, scope: str, key: str, value: Any) -> None:
        with self._lock:
            k = (scope, key)
            if k in self._data:
                raise KeyError(f"Stash key already written: {k}")
            self._data[k] = value

    def take(self, scope: str, key: str) -> Any:
        with self._lock:
            return self._data.pop((scope, key), None)


def parse_pipe_spec(raw: str) -> list[tuple[str, list[str]]]:
    """Parse WPT-style `fn1(a,b)|fn2(c)` query pipe syntax."""
    if not raw:
        return []
    out: list[tuple[str, list[str]]] = []
    for part in raw.split("|"):
        part = part.strip()
        if not part:
            continue
        m = re.fullmatch(r"([a-zA-Z0-9_]+)(?:\((.*)\))?", part)
        if not m:
            continue
        name = m.group(1).lower()
        args = [a.strip() for a in m.group(2).split(",")] if m.group(2) else []
        out.append((name, args))
    return out


@dataclass
class AdvRoute:
    body: bytes = b""
    content_type: str = "application/octet-stream"
    status: int = 200
    headers: dict[str, str] = field(default_factory=dict)
    accept_ranges: bool = True
    etag: str | None = None
    raw_asis: bytes | None = None
    # Optional callable(handler, attempt, query_params) -> AdvRoute | None
    dynamic: Callable[..., "AdvRoute | None"] | None = None


class WireLogger:
    """Thread-safe JSONL wire logger compatible with scripts/dev_logs.py --extra."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self._lock = threading.Lock()
        self.events: list[dict[str, Any]] = []
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)

    def emit(self, message: str, *, level: str = "INFO", tier: str = "server",
             subsystem: str = "gauntlet:server", duration_ms: float | None = None,
             context: dict[str, Any] | None = None) -> None:
        rec = {
            "epoch_ms": int(time.time() * 1000),
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime()),
            "level": level,
            "tier": tier,
            "subsystem": subsystem,
            "message": message,
            "session_id": "gauntlet",
            "duration_ms": duration_ms,
            "context": context or {},
        }
        with self._lock:
            self.events.append(rec)
            if self.path is not None:
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, separators=(",", ":")) + "\n")


class AdversarialServer:
    """Local HTTP/1.1 + raw-wire server with composable pipes, Range chaos, and wire JSONL."""

    def __init__(self, *, log_path: Path | None = None) -> None:
        self._lock = threading.Lock()
        self._routes: dict[str, AdvRoute] = {}
        self._attempts: dict[str, int] = {}
        self._limit_until: dict[str, float] = {}
        self._request_times: dict[str, list[float]] = {}
        self.stash = WriteOnceStash()
        self.wire = WireLogger(log_path)
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args: object) -> None:
                return

            def _handle(self, method: str) -> None:
                t0 = time.monotonic()
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
                pipes = parse_pipe_spec((qs.get("pipe") or [""])[0])

                with outer._lock:
                    base_route = outer._routes.get(path)
                    attempt = outer._attempts.get(path, 0) + 1
                    if method == "GET":
                        outer._attempts[path] = attempt
                    outer._request_times.setdefault(path, []).append(t0)

                if base_route is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    outer.wire.emit(f"{method} {path} -> 404", level="WARN", context={"attempt": attempt})
                    return

                route = base_route.dynamic(self, attempt, qs) if base_route.dynamic else base_route
                if route is None:
                    return

                # Raw `.asis` escape (WPT AsIsHandler): write verbatim bytes and close.
                if route.raw_asis is not None:
                    self.connection.sendall(route.raw_asis)
                    self.close_connection = True
                    outer.wire.emit(
                        f"{method} {path} -> RAW_ASIS ({len(route.raw_asis)}B)",
                        duration_ms=(time.monotonic() - t0) * 1000,
                        context={"attempt": attempt},
                    )
                    return

                status = route.status
                body = route.body
                hdrs = dict(route.headers)
                etag = route.etag
                accept_ranges = route.accept_ranges
                chunk_size = 65536
                chunk_delay = 0.0
                die_after: int | None = None
                ignore_range = False
                shift_range = 0
                raw_20b = False
                faults_applied: list[str] = []

                for fn, args in pipes:
                    if fn == "status" and args:
                        status = int(args[0])
                        faults_applied.append(f"status({status})")
                    elif fn == "header" and len(args) >= 2:
                        hdrs[args[0]] = args[1]
                    elif fn == "trickle" and len(args) >= 2:
                        chunk_delay = float(args[0])
                        chunk_size = max(1, int(args[1]))
                        faults_applied.append(f"trickle({chunk_delay},{chunk_size})")
                    elif fn == "slice" and len(args) >= 2:
                        s = int(args[0]) if args[0] and args[0] != "null" else None
                        e = int(args[1]) if args[1] and args[1] != "null" else None
                        body = body[s:e]
                        faults_applied.append(f"slice({s},{e})")
                    elif fn == "die_after" and args:
                        only_attempt = int(args[1]) if len(args) >= 2 else 1
                        if attempt == only_attempt:
                            die_after = int(args[0])
                            faults_applied.append(f"die_after({die_after})")
                    elif fn == "ignore_range":
                        ignore_range = True
                        faults_applied.append("ignore_range")
                    elif fn == "shift_range" and args:
                        shift_range = int(args[0])
                        faults_applied.append(f"shift_range({shift_range})")
                    elif fn == "flip_etag":
                        after_n = int(args[0]) if args else 1
                        if attempt > after_n:
                            etag = f'"{etag or "v"}-flipped-{attempt}"'
                            faults_applied.append("flip_etag")
                    elif fn == "raw_20b":
                        raw_20b = True
                        chunk_size = 20
                        faults_applied.append("raw_20b")
                    elif fn == "limit_429":
                        win = float(args[0]) if args else 1.0
                        extend = bool(int(args[1])) if len(args) >= 2 else True
                        now = time.monotonic()
                        with outer._lock:
                            until = outer._limit_until.get(path, 0.0)
                            if attempt == 1:
                                outer._limit_until[path] = now + win
                                until = now + win
                            if now < until:
                                if extend and attempt > 1:
                                    outer._limit_until[path] = now + win
                                rem = max(1, int(outer._limit_until[path] - now + 0.99))
                                self.send_response(429, "Too Many Requests")
                                self.send_header("Retry-After", str(rem))
                                self.send_header("Content-Length", "0")
                                self.send_header("Connection", "close")
                                self.end_headers()
                                outer.wire.emit(
                                    f"{method} {path} -> 429 (Retry-After={rem})",
                                    level="WARN",
                                    context={"attempt": attempt, "injected_fault": True, "extended": extend and attempt > 1},
                                )
                                return

                range_hdr = self.headers.get("Range") or ""
                if method == "GET" and range_hdr.startswith("bytes=") and accept_ranges and not ignore_range and status == 200:
                    spec = range_hdr[len("bytes="):].split(",", 1)[0].strip()
                    if "-" in spec:
                        s_txt, e_txt = spec.split("-", 1)
                        total = len(body)
                        start = int(s_txt) if s_txt else max(0, total - int(e_txt or 0))
                        end = int(e_txt) if e_txt else total - 1
                        if start >= total or end < start:
                            self.send_response(416, "Range Not Satisfiable")
                            self.send_header("Content-Range", f"bytes */{total}")
                            self.send_header("Content-Length", "0")
                            self.send_header("Connection", "close")
                            self.end_headers()
                            outer.wire.emit(f"{method} {path} -> 416 ({range_hdr})", level="WARN", context={"attempt": attempt})
                            return
                        end = min(end, total - 1)
                        rep_start = max(0, start + shift_range)
                        rep_end = min(total - 1, end + shift_range)
                        body = body[rep_start: rep_end + 1]
                        status = 206
                        hdrs["Content-Range"] = f"bytes {rep_start}-{rep_end}/{total}"

                advertised_len = (die_after + 1) if die_after is not None else len(body)
                self.send_response(status)
                self.send_header("Content-Type", route.content_type)
                self.send_header("Content-Length", str(advertised_len))
                self.send_header("Accept-Ranges", "bytes" if accept_ranges else "none")
                self.send_header("Connection", "close")
                if etag:
                    self.send_header("ETag", etag)
                for k, v in hdrs.items():
                    self.send_header(k, v)
                self.end_headers()

                sent = 0
                if method != "HEAD":
                    limit = min(len(body), die_after) if die_after is not None else len(body)
                    step = 20 if raw_20b else chunk_size
                    pos = 0
                    since_sleep = 0
                    while pos < limit:
                        part = body[pos: min(limit, pos + step)]
                        try:
                            self.wfile.write(part)
                            self.wfile.flush()
                        except OSError:
                            break
                        pos += len(part)
                        sent += len(part)
                        since_sleep += len(part)
                        if chunk_delay > 0 and pos < limit and since_sleep >= chunk_size:
                            since_sleep = 0
                            time.sleep(chunk_delay)
                    if die_after is not None:
                        _send_tcp_rst(self.connection)
                        self.close_connection = True

                outer.wire.emit(
                    f"{method} {path} -> {status} ({sent}B{', ' + ','.join(faults_applied) if faults_applied else ''})",
                    level="WARN" if (status >= 400 or die_after is not None) else "INFO",
                    duration_ms=(time.monotonic() - t0) * 1000,
                    context={
                        "attempt": attempt,
                        "range": range_hdr or None,
                        "accept_encoding": self.headers.get("Accept-Encoding"),
                        "faults": faults_applied,
                        "injected_fault": bool(faults_applied),
                    },
                )

            def do_GET(self) -> None:  # noqa: N802
                self._handle("GET")

            def do_HEAD(self) -> None:  # noqa: N802
                self._handle("HEAD")

            def do_POST(self) -> None:  # noqa: N802
                n = int(self.headers.get("Content-Length") or 0)
                if n > 0:
                    self.rfile.read(n)
                self._handle("POST")

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()

    @property
    def port(self) -> int:
        return int(self._server.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def set_route(self, path: str, route: AdvRoute) -> None:
        with self._lock:
            self._routes[path] = route

    def retry_gaps(self, path: str) -> list[float]:
        """Return inter-request gaps in seconds (curl TimedReplies pattern)."""
        with self._lock:
            ts = list(self._request_times.get(path, []))
        return [ts[i] - ts[i - 1] for i in range(1, len(ts))]

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=2.0)


class ByteBudgetProxy:
    """Lightweight TCP relay injecting byte-budget RSTs and swizzle stalls (curl MitmServer + FDB)."""

    def __init__(self, target_host: str, target_port: int, *,
                 fwd_limit_bytes: int | None = None, swizzle_delay_s: float = 0.0,
                 log_path: Path | None = None) -> None:
        self.target = (target_host, target_port)
        self.fwd_limit_bytes = fwd_limit_bytes
        self.swizzle_delay_s = swizzle_delay_s
        self.wire = WireLogger(log_path)
        self._stop = threading.Event()
        self._conn_count = 0
        self._lock = threading.Lock()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(64)
        self._sock.settimeout(0.1)
        self.port = int(self._sock.getsockname()[1])
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)
        self._thread.start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                client, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self._lock:
                self._conn_count += 1
                cid = self._conn_count
            threading.Thread(target=self._relay, args=(client, cid), daemon=True).start()

    def _relay(self, client: socket.socket, cid: int) -> None:
        try:
            upstream = socket.create_connection(self.target, timeout=5.0)
        except OSError:
            client.close()
            return
        limit = self.fwd_limit_bytes if cid == 1 else None
        swizzle = self.swizzle_delay_s if (cid % 2 == 1 and self.swizzle_delay_s > 0) else 0.0

        def _pump(src: socket.socket, dst: socket.socket, byte_limit: int | None, stall_s: float) -> None:
            sent = 0
            try:
                while not self._stop.is_set():
                    data = src.recv(8192)
                    if not data:
                        break
                    if stall_s > 0 and sent == 0:
                        self.wire.emit(f"Proxy swizzle stall conn#{cid} ({stall_s}s)", level="WARN", tier="nemesis",
                                       subsystem="gauntlet:nemesis", context={"injected_fault": True})
                        time.sleep(stall_s)
                    if byte_limit is not None and sent + len(data) > byte_limit:
                        head = data[: max(0, byte_limit - sent)]
                        if head:
                            dst.sendall(head)
                        self.wire.emit(f"Proxy byte-budget RST conn#{cid} at {byte_limit}B", level="WARN", tier="nemesis",
                                       subsystem="gauntlet:nemesis", context={"injected_fault": True})
                        _send_tcp_rst(dst)
                        return
                    dst.sendall(data)
                    sent += len(data)
            except OSError:
                pass
            finally:
                try:
                    dst.shutdown(socket.SHUT_WR)
                except OSError:
                    pass

        t1 = threading.Thread(target=_pump, args=(client, upstream, None, 0.0), daemon=True)
        t2 = threading.Thread(target=_pump, args=(upstream, client, limit, swizzle), daemon=True)
        t1.start(); t2.start()
        t1.join(timeout=15.0); t2.join(timeout=15.0)
        for s in (client, upstream):
            try:
                s.close()
            except OSError:
                pass

    def close(self) -> None:
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._thread.join(timeout=2.0)

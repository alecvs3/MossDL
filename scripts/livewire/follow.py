"""Persistent LiveWire watch for agents whose tooling turns each stdout line into a message.

Differs from ``stream_live``: it survives app restarts, reports connection changes on
stdout, lists bundles still pending in the triage queue on start, and prints only
bundles and errors, with repeats collapsed.
"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any, Callable

import dev_logs

# The hub pings every 15 s, so three missed pings mean the connection is dead.
STREAM_TIMEOUT_SECS = 45.0
RECONNECT_SECS = 1.0
REPEAT_WINDOW_SECS = 60.0
RECONNECT_REPLAY = 500
MAX_LINE_CHARS = 400


class JsonlTail:
    """Incremental JSONL reader that never drops a half-written last line."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.pos = path.stat().st_size if path.is_file() else 0

    def read(self) -> list[dict[str, Any]]:
        try:
            if self.path.stat().st_size < self.pos:
                self.pos = 0  # file rotated
            with self.path.open("rb") as fh:
                fh.seek(self.pos)
                chunk = fh.read()
        except OSError:
            return []  # absent until Python first wakes, or mid-rotation: retried next poll
        complete = chunk[: chunk.rfind(b"\n") + 1]
        self.pos += len(complete)
        events: list[dict[str, Any]] = []
        for raw in complete.splitlines():
            try:
                ev = json.loads(raw.decode("utf-8", errors="replace"))
            except json.JSONDecodeError:
                continue
            if isinstance(ev, dict):
                events.append(ev)
        return events


class EventReporter:
    """Selects, deduplicates and prints events. Safe to call from both reader threads."""

    def __init__(self, start_epoch_ms: int, *, include_warnings: bool = False,
                 emit: Callable[[str], None] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.start_epoch_ms = start_epoch_ms
        self.min_weight = dev_logs.LEVEL_WEIGHTS["WARN" if include_warnings else "ERROR"]
        self._emit = emit or (lambda line: print(line, flush=True))
        self._clock = clock
        self._lock = threading.Lock()
        self._seen: set[tuple[Any, ...]] = set()
        self._seen_order: deque[tuple[Any, ...]] = deque()
        self._repeats: dict[str, tuple[float, int]] = {}
        self._bundles: set[str] = set()

    def status(self, text: str) -> None:
        with self._lock:
            self._emit(f"[LiveWire] {text}")

    def bundle(self, bundle_id: str, note: Any, trigger: Any, *, pending: bool = False) -> None:
        with self._lock:
            if bundle_id in self._bundles:
                return
            self._bundles.add(bundle_id)
            label = "PENDING BUNDLE" if pending else "NEW BUNDLE"
            self._emit(f"[LiveWire] {label} {bundle_id} ({trigger}): {str(note)[:MAX_LINE_CHARS]!r}")

    def event(self, ev: dict[str, Any]) -> None:
        if int(ev.get("epoch_ms") or 0) < self.start_epoch_ms:
            return
        if ev.get("subsystem") == "livewire:bundle":
            ctx = ev.get("context") if isinstance(ev.get("context"), dict) else {}
            if ctx.get("bundle_id"):
                self.bundle(str(ctx["bundle_id"]), ctx.get("note"), ctx.get("trigger"))
                return
        level = str(ev.get("level") or "INFO").upper()
        if dev_logs.LEVEL_WEIGHTS.get(level, 2) < self.min_weight:
            return
        key = (ev.get("tier"), ev.get("session_id"), ev.get("id"), ev.get("epoch_ms"))
        with self._lock:
            if key in self._seen:
                return
            self._seen.add(key)
            self._seen_order.append(key)
            if len(self._seen_order) > 4000:
                self._seen.discard(self._seen_order.popleft())
            self._print_collapsed(ev)

    def _print_collapsed(self, ev: dict[str, Any]) -> None:
        shape = f"{ev.get('subsystem')}|{re.sub(r'[0-9a-f-]{8,}|[0-9]+', '#', str(ev.get('message')))}"
        now = self._clock()
        last, hidden = self._repeats.get(shape, (None, 0))
        if last is not None and now - last < REPEAT_WINDOW_SECS:
            self._repeats[shape] = (last, hidden + 1)
            return
        self._repeats[shape] = (now, 0)
        suffix = f"  [+{hidden} similar since last shown]" if hidden else ""
        self._emit(dev_logs.format_event_line(ev)[:MAX_LINE_CHARS] + suffix)


def _tail_engine(tail: JsonlTail, reporter: EventReporter, stop: threading.Event) -> None:
    while not stop.wait(0.25):
        for ev in tail.read():
            reporter.event(ev)


def _read_stream(meta: dict[str, Any], reporter: EventReporter, on_open: Callable[[], None]) -> None:
    """Print events until the hub goes away. Raises OSError on disconnect or silence."""
    req = urllib.request.Request(
        f"http://127.0.0.1:{meta['port']}/stream?replay={RECONNECT_REPLAY}",
        headers={"Authorization": f"Bearer {meta['token']}"},
    )
    with urllib.request.urlopen(req, timeout=STREAM_TIMEOUT_SECS) as resp:
        on_open()
        for raw_line in resp:
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line.startswith("data:"):
                continue
            try:
                ev = json.loads(line[5:])
            except json.JSONDecodeError:
                continue
            if isinstance(ev, dict):
                reporter.event(ev)


def follow(logs_dir: Path, load_meta: Callable[[Path], dict[str, Any] | None], *,
           include_warnings: bool = False, since_secs: float = 0.0) -> int:
    from livewire.triage import sync_bundles

    reporter = EventReporter(int((time.time() - since_secs) * 1000), include_warnings=include_warnings)
    for item in sync_bundles(logs_dir):
        if item.get("status") == "pending":
            reporter.bundle(item["bundle_id"], item.get("note"), item.get("trigger"), pending=True)

    stop = threading.Event()
    threading.Thread(
        target=_tail_engine,
        args=(JsonlTail(logs_dir / "engine.jsonl"), reporter, stop),
        name="livewire-engine-tail",
        daemon=True,
    ).start()

    connected: bool | None = None

    def on_open() -> None:
        nonlocal connected
        connected = True
        reporter.status(f"Connected to session {meta.get('session_id')} (pid {meta.get('pid')})")

    try:
        while True:
            meta = load_meta(logs_dir)
            reason = "no livewire.json"
            if meta:
                try:
                    _read_stream(meta, reporter, on_open)
                    reason = "stream closed"
                except (OSError, KeyError) as exc:
                    reason = f"{type(exc).__name__}: {exc}"
            if connected is not False:
                connected = False
                reporter.status(f"App not reachable ({reason}). Waiting for it to start.")
            time.sleep(RECONNECT_SECS)
    except KeyboardInterrupt:
        return 0
    finally:
        stop.set()

"""Live event stream for dashboards: ``results/<run_id>.events.jsonl``.

One JSON object per line, ``{"t": epoch seconds, "type": ..., ...}``, flushed as it is
written (METHODOLOGY section 8 lists the types and fields). Events are a progress feed only:
statistics come from ``<run_id>.jsonl``, and the harness reads nothing back from here.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

SUFFIX = ".events.jsonl"
MiB = 1024 * 1024


class EventLog:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._handle = path.open("a", encoding="utf-8", newline="\n")

    def emit(self, event_type: str, **fields) -> None:
        line = json.dumps({"t": round(time.time(), 3), "type": event_type, **fields}, default=str)
        with self._lock:
            self._handle.write(line + "\n")
            self._handle.flush()

    def heartbeat(self, active: str, interval_s: float = 5.0) -> "Heartbeat":
        return Heartbeat(self, active, interval_s)

    def close(self) -> None:
        with self._lock:
            self._handle.close()


class Heartbeat:
    """``with events.heartbeat("scenario/client/round"):`` one event now, then every interval."""

    def __init__(self, log: EventLog, active: str, interval_s: float) -> None:
        self._log, self._active, self._interval = log, active, interval_s
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="bench-heartbeat", daemon=True)

    def _loop(self) -> None:
        while True:
            self._log.emit("heartbeat", active=self._active)
            if self._stop.wait(self._interval):
                return

    def __enter__(self) -> "Heartbeat":
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        self._stop.set()
        self._thread.join()


def trial_end_fields(record: dict) -> dict:
    """The ``trial_end`` payload of one finalized record; a metric nobody measured is null."""
    rate = record["throughput"]["goodput_bytes_per_s"]
    res, noise = record.get("resources") or {}, record.get("noise") or {}
    peak = res.get("peak_tree_wset_bytes")
    return {"scenario": record["scenario"]["name"], "policy": record["client"]["policy"],
            "client": record["client"]["adapter"], "round": record["round"], "warmup": record["warmup"],
            "status": record["status"], "goodput_mibs": None if rate is None else round(rate / MiB, 3),
            "total_s": record["timing"]["total_s"], "cpu_s": res.get("cpu_seconds"),
            "peak_rss_mib": None if peak is None else round(peak / MiB, 1),
            "noise_avg_pct": noise.get("outside_cpu_pct_machine"),
            "rejected": bool(noise.get("rejected")), "error": record["error"]}

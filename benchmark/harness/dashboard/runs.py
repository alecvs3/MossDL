"""Past runs: listing, summaries (harness.aggregate) and resuming."""

from __future__ import annotations

import csv
import io
import json
import logging
import threading

from .. import aggregate
from . import config, paths, plan as planning, procs, progress
from .paths import BadRequest

log = logging.getLogger("dashboard.runs")
_lock = threading.Lock()
_cache: dict[tuple, tuple[float, int, object]] = {}


def _cached(kind: str, rid: str, build):
    """Build once per (file size, mtime); bootstrap statistics are too costly to repeat."""
    path = paths.file(rid, "jsonl")
    if not path.is_file():
        raise BadRequest(f"{rid} has no results file yet")
    stat = path.stat()
    with _lock:
        hit = _cache.get((kind, rid))
        if hit is None or hit[:2] != (stat.st_mtime, stat.st_size):
            hit = _cache[(kind, rid)] = (stat.st_mtime, stat.st_size, build(rid))
        return hit[2]


def records(rid: str) -> tuple[list[dict], int]:
    """Complete records plus the number of unreadable lines. A run in progress may leave a
    half-written last line; it is not an error."""
    good, bad = [], 0
    lines = paths.file(rid, "jsonl").read_bytes().split(b"\n")
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            good.append(json.loads(line))
        except ValueError as exc:
            if number < len(lines):
                bad += 1
                log.warning("%s.jsonl line %d unreadable: %s", rid, number, exc)
    return good, bad


# ---- listing -------------------------------------------------------------------------
def _describe(rid: str) -> dict:
    items, bad = records(rid)
    stamps = [t for r in items for t in (r["timing"].get("submitted_at"), r["timing"].get("completed_at")) if t]
    measured = [r for r in items if not r["warmup"] and not (r.get("noise") or {}).get("rejected")]
    return {"run_id": rid, "records": len(items), "bad_lines": bad,
            "ok": sum(r["status"] == "ok" for r in measured), "measured": len(measured),
            "scenarios": sorted({r["scenario"]["name"] for r in items}),
            "clients": sorted({r["client"]["adapter"] for r in items}),
            "policies": sorted({r["client"]["policy"] for r in items}),
            "first": min(stamps, default=None), "last": max(stamps, default=None)}


def listing() -> list[dict]:
    active = {r["run_id"] for r in procs.runners()}
    out = []
    for rid in paths.run_ids():
        if not paths.file(rid, "jsonl").is_file():
            out.append({"run_id": rid, "records": 0, "measured": 0, "ok": 0, "scenarios": [], "clients": [],
                        "policies": [], "first": None, "last": None, "active": rid in active})
            continue
        try:
            out.append({**_cached("describe", rid, _describe), "active": rid in active})
        except (KeyError, TypeError) as exc:
            log.warning("results/%s.jsonl is not a benchmark run: %s", rid, exc)
            out.append({"run_id": rid, "error": f"not a benchmark result file ({exc})", "active": rid in active})
    return out


# ---- summary -------------------------------------------------------------------------
def _point(record: dict) -> dict:
    values = {name: getter(record) for name, getter in aggregate.METRICS.items()}
    return {"scenario": record["scenario"]["name"], "client": record["client"]["name"],
            "policy": record["client"]["policy"], "mode": record["client"].get("mode") or "", "round": record["round"],
            **{k: values[k] for k in ("goodput_mib_s", "cpu_s", "peak_wset_mib", "total_s", "outside_cpu_pct")}}


def _summary(rid: str) -> dict:
    items, bad = records(rid)
    rows = aggregate.summarize(items)
    ids = {r["client"]["name"]: r["client"]["adapter"] for r in items}
    for row in rows:
        row["adapter"] = ids.get(row["client"])
    env = paths.read_json(paths.file(rid, "env.json"))
    points = [_point(r) for r in items if r["status"] == "ok" and not r["warmup"]
              and not (r.get("noise") or {}).get("rejected")]
    sources = {r["scenario"]["source"] for r in items}
    args = env.get("argv") or {}
    setup = "public internet" if sources == {"public"} else "external server" if args.get("server_url") else "loopback"
    return {"run_id": rid, "rows": rows, "points": points, "bad_lines": bad, "setup": setup,
            "env": {k: env.get(k) for k in ("captured_at", "os", "cpu", "logical_cpus", "ram_bytes", "power_scheme",
                                            "defender_realtime", "isolation")},
            "scenario_bytes": {r["scenario"]["name"]: r["scenario"]["total_bytes"] for r in items}}


def summary(rid: str) -> dict:
    return {**_cached("summary", rid, _summary), "active": procs.runner_for(rid) is not None}


def summary_csv(rid: str) -> bytes:
    rows = [{k: v for k, v in row.items() if k != "adapter"} for row in _cached("summary", rid, _summary)["rows"]]
    if not rows:
        raise BadRequest(f"{rid} has no measured trials yet")
    fields = sorted({key for row in rows for key in row}, key=lambda k: (k not in rows[0], k))  # as aggregate.main
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=fields, lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode("utf-8")


# ---- resume --------------------------------------------------------------------------
def resume_plan(rid: str) -> tuple[dict, list[dict]]:
    """(config, trials still missing per scenario/policy) for the runner's own ``--resume``.

    The runner decides what is really left and refuses if anything that shapes a trial changed.
    """
    run_config = config.saved(rid)
    wanted = planning.Plan.from_args({**run_config, "scenario": run_config["scenarios"],
                                      "client": run_config["clients"]})
    done, skipped = set(), set()
    for record in records(rid)[0] if paths.file(rid, "jsonl").is_file() else []:
        trial = progress.trial_from_record(record)
        key = (trial["scenario"], trial["policy"], trial["client"], trial["round"])
        if trial["status"] == "unsupported":
            skipped.add(key[:3])
        elif trial["status"] == "ok" and not trial["rejected"]:
            done.add(key)
    missing = planning.unfinished(wanted, done, skipped)
    if not missing and not run_config["adaptive"]:
        raise BadRequest(f"{rid} is complete; nothing to resume")
    return run_config, [{"scenario": s, "policy": p, "trials": n} for (s, p), n in missing.items()]


def resume(rid: str, allow_concurrent: bool) -> dict:
    run_config, missing = resume_plan(rid)
    return {**procs.start(run_config, resume=True, allow_concurrent=allow_concurrent), "missing": missing}

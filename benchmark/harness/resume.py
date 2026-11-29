"""``--resume``: check that a run can be continued, and load what it already recorded.

A resume is refused, with every reason, unless the parameters that shape a trial or the
stopping rule are the ones in ``<run_id>.env.json``, the scenarios still have the recorded
payload and profile, the clients have the recorded versions, and no other process is
writing the run.
"""

from __future__ import annotations

import json
from pathlib import Path

import psutil

COMPARED = ("policy", "connections", "concurrent", "trials", "warmup", "server_url", "public_url", "public_sha256",
            "public_size", "sample_interval", "seed", "desktop", "priority", "cpus", "harness_priority",
            "harness_cpus", "manage_apps", "max_outside_cpu", "noise_retries", "adaptive", "max_trials",
            "ci_target", "slow_cap")


class Refused(RuntimeError):
    def __init__(self, reasons: list[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = reasons


def load(out: Path, args, options_of, defaults: dict) -> tuple[list[dict], bytes]:
    """(records, dropped partial last line). ([], b"") when the run id was never started."""
    env_path = out.with_name(f"{args.run_id}.env.json")
    other = _writer(args.run_id)
    if other:
        raise Refused([f"pid {other} is still running --run-id {args.run_id}"])
    if not env_path.exists():
        if out.exists():
            raise Refused([f"{env_path.name} is missing, so the original parameters are unknown"])
        print(f"[resume] no run {args.run_id!r} yet; starting it", flush=True)
        return [], b""
    before = json.loads(env_path.read_text(encoding="utf-8")).get("argv") or {}
    reasons = _differences(before, vars(args), options_of, defaults)
    if reasons:
        raise Refused(reasons)
    return _records(out) if out.exists() else ([], b"")


def _differences(before: dict, now: dict, options_of, defaults: dict) -> list[str]:
    reasons = []
    for key in COMPARED:  # a flag newer than the original run counts as its default there
        old = before.get(key, defaults.get(key))
        if old != now[key]:
            reasons.append(f"--{key.replace('_', '-')} was {old!r}, now {now[key]!r}")
    for key in ("scenario", "client"):
        old, new = list(dict.fromkeys(before.get(key) or [])), list(dict.fromkeys(now[key]))
        if old != new:
            reasons.append(f"--{key} list was {old}, now {new}")
    old, new = options_of(before.get("opt") or []), options_of(now["opt"])
    for client in sorted(set(old) | set(new)):  # values stay out of the message: some are tokens
        a, b = old.get(client, {}), new.get(client, {})
        reasons += [f"--opt {client}.{name} differs" for name in sorted(set(a) | set(b)) if a.get(name) != b.get(name)]
    return reasons


def _records(out: Path) -> tuple[list[dict], bytes]:
    data = out.read_bytes()
    body, _, tail = data.rpartition(b"\n")
    try:
        records = [json.loads(line) for line in body.splitlines() if line.strip()]
    except ValueError as exc:
        raise Refused([f"{out.name} is damaged before its last line: {exc}"]) from exc
    if tail.strip():  # the run died while appending: drop the fragment, the trial is re-run
        print(f"[resume] dropping a partial last line ({len(tail)} bytes) from {out.name}", flush=True)
        with out.open("r+b") as handle:
            handle.truncate(len(data) - len(tail))
    return records, tail.strip()


def check_scenarios(records: list[dict], scenario_list) -> None:
    current = {s.name: (s.total_bytes, s.profile.to_dict()) for s in scenario_list}
    reasons = []
    for name in dict.fromkeys(r["scenario"]["name"] for r in records):
        seen = [(r["scenario"]["total_bytes"], r["scenario"]["profile"]) for r in records
                if r["scenario"]["name"] == name]
        if name not in current or any(item != current[name] for item in seen):
            reasons.append(f"scenario {name} no longer matches its recorded payload/profile")
    if reasons:
        raise Refused(reasons)


def check_versions(records: list[dict], clients: dict) -> None:
    reasons = []
    for name, adapter in clients.items():
        if getattr(adapter, "_unavailable", None):
            continue  # nothing will be measured with it; it stays recorded as unsupported
        old = {r["client"]["version"] for r in records if r["client"]["adapter"] == name and r["status"] == "ok"}
        now = adapter.version() if old else None
        if old and old != {now}:
            reasons.append(f"{name} version was {sorted(map(str, old))}, now {now!r}")
    if reasons:
        raise Refused(reasons)


def environment_path(out_dir: Path, run_id: str) -> Path:
    """The first unused ``<run_id>.resume-N.env.json``; the original env.json is never rewritten."""
    number = 1
    while (path := out_dir / f"{run_id}.resume-{number}.env.json").exists():
        number += 1
    return path


def _writer(run_id: str) -> int | None:
    """pid of another runner of this run id. Ancestors are skipped: the Windows Python
    launcher shows up as a parent with the same command line."""
    me = psutil.Process()
    mine = {me.pid, *(p.pid for p in me.parents())}
    for proc in psutil.process_iter(["cmdline"]):
        argv = proc.info["cmdline"] or []
        if proc.pid not in mine and "harness.runner" in " ".join(argv).replace("\\", ".").replace("/", ".") \
                and any(a == "--run-id" and b == run_id for a, b in zip(argv, argv[1:])):
            return proc.pid
    return None

"""Run the rounds of one scenario: interleaved trials, noise re-runs, records and events."""

from __future__ import annotations

import random
import shutil
import time
from pathlib import Path

from . import isolation, schema, trial
from .events import EventLog, trial_end_fields
from .progress import Cell, Plan, clock
from .server import BenchServer


def client_info(adapter, job_or_none, policy: str) -> dict:
    return {"name": adapter.display_name, "adapter": adapter.name, "version": adapter.version(),
            "mode": getattr(adapter, "mode", None), "policy": policy, "automation": adapter.automation,
            "settings": adapter.applied_settings(job_or_none) if job_or_none else {}}


def policies_of(args) -> list[str]:
    return ["defaults", "equalized"] if args.policy == "both" else [args.policy]


def run_scenario(scenario, args, clients: dict, out: Path, rng: random.Random, plan: Plan, events: EventLog) -> None:
    cells = {(policy, name): plan.cells[scenario.name, policy, name]
             for policy in policies_of(args) for name in clients}
    needed = any(c.needs_measuring() or (c.unavailable and not c.unsupported_recorded) for c in cells.values())
    server = None
    base_url = args.server_url
    if needed and scenario.kind in ("http", "hls", "resume") and not base_url:
        server = BenchServer("127.0.0.1", 0, scenario.profile).start_background()
        base_url = server.base_url
    link = trial.ServerLink(base_url) if base_url and scenario.kind != "public" else None
    try:
        for policy in policies_of(args):
            group = {name: cells[policy, name] for name in clients}
            active = any(c.needs_measuring() for c in group.values())
            if active:
                events.emit("scenario_start", scenario=scenario.name, policy=policy)
                print(f"[eta] {scenario.name}/{policy}: {clock(plan.eta_s())} left in the run", flush=True)
            for round_index in range(args.warmup + next(iter(group.values())).rule.max_trials):
                if args.adaptive and round_index and not any(c.needs_measuring() for c in group.values()):
                    break
                order = list(clients.items())
                if args.adaptive:  # rounds per cell vary, so each round seeds itself: a resume sees the same order
                    random.Random(f"{args.seed}/{scenario.name}/{policy}/{round_index}").shuffle(order)
                else:
                    rng.shuffle(order)  # interleave clients so drift/time-of-day hits all of them
                for name, adapter in order:
                    cell = group[name]
                    unreported = cell.unavailable and not cell.unsupported_recorded
                    if needed and (unreported or cell.wants(round_index)):
                        run_slot(adapter, cell, round_index, args, base_url, link, out, plan, events)
            if active:
                events.emit("scenario_end", scenario=scenario.name, policy=policy)
    finally:
        if server:
            server.stop()


def run_slot(adapter, cell: Cell, round_index: int, args, base_url, link, out: Path, plan: Plan, events) -> None:
    """One client's turn in a round: the trial plus any noise re-runs."""
    scenario, policy = cell.scenario, cell.policy
    dest = Path(args.work_dir) / args.run_id / f"{scenario.name}-{cell.client}-{policy}-{round_index}" / "dl"
    job = trial.build_job(scenario, base_url, dest, policy, args.connections, args.concurrent)
    warmup = round_index < args.warmup

    def fresh() -> dict:
        return schema.new_record(args.run_id, scenario, client_info(adapter, job, policy),
                                 trial=max(0, round_index - args.warmup), round_index=round_index, warmup=warmup)

    def store(record: dict) -> None:
        schema.append(out, record)
        plan.note(record)
        report(record)
        events.emit("trial_end", **trial_end_fields(record))

    reason = getattr(adapter, "_unavailable", None) or adapter.unsupported_reason(job)
    if reason:
        cell.unavailable = reason
        if not cell.unsupported_recorded:  # one 'unsupported' record per client/scenario/policy
            record = fresh()
            record.update(status="unsupported", error=reason)
            cell.take(schema.finalize(record))
            store(record)
        return
    where = {"scenario": scenario.name, "client": cell.client, "round": round_index}
    index, total, record = plan.finished + 1, plan.total(), None
    # A resumed round has used up the attempts that were rejected before the interruption.
    for attempt in range(min(cell.rejected[round_index], args.noise_retries), args.noise_retries + 1):
        began = time.perf_counter()
        record = fresh()  # a re-run gets its own record; the rejected one stays in the file
        events.emit("trial_start", **where, policy=policy, warmup=warmup, index=index, total=total,
                    est_seconds=round(plan.trial_s(cell), 1), eta_seconds=round(plan.eta_s(), 1))
        with events.heartbeat(f"{scenario.name}/{cell.client}/{round_index}"):
            rejected = run_trial(adapter, scenario, job, record, link, args, attempt)
        cell.take(schema.finalize(record))
        if cell.rule.adaptive and not warmup:
            record["adaptive"] = cell.adaptive_note()
        store(record)
        plan.estimator.observe(cell, record, time.perf_counter() - began)
        if not rejected:
            break
        events.emit("noise_reject", **where, avg_pct=record["noise"]["outside_cpu_pct_machine"],
                    threshold=args.max_outside_cpu, attempt=attempt)
    cell.tried.add(round_index)
    plan.finished += 1
    if record["status"] == "ok" or not args.keep_failed:
        shutil.rmtree(dest.parent, ignore_errors=True)
    if cell.stop:
        print(f"[adaptive] {scenario.name}/{cell.client}/{policy}: stopped after {len(cell.rounds)} rounds "
              f"({cell.stop})", flush=True)


def run_trial(adapter, scenario, job, record: dict, link, args, attempt: int) -> bool:
    """Run one attempt; True when the noise guard rejects it and it must be re-run."""
    record["isolation"] = {**isolation.settings(), "app": getattr(adapter, "_hosting", None)}
    trial.run(adapter, scenario, job, record, link, args.sample_interval)
    try:
        adapter.cleanup()
    except Exception as exc:
        record["notes"].append(f"cleanup: {type(exc).__name__}: {exc}"[:200])
    if record["status"] != "ok" and isolation.settings().get("desktop"):
        titles = [w["title"] for w in isolation.windows()]
        record["notes"].append(f"windows on the benchmark desktop: {titles}"[:400])
    return noise_guard(record, args, attempt)


def noise_guard(record: dict, args, attempt: int) -> bool:
    noise = record.get("noise")
    if args.max_outside_cpu is None or noise is None or record["warmup"]:
        return False
    noise.update(threshold_pct=args.max_outside_cpu, attempt=attempt)
    if noise["outside_cpu_pct_machine"] <= args.max_outside_cpu:
        return False
    top = ", ".join(f"{p['name']} {p['cpu_s']}s" for p in noise["outside_top"][:3])
    label = f"[noise] {record['client']['name']} round {record['round']}: outside CPU " \
            f"{noise['outside_cpu_pct_machine']:.1f}% > {args.max_outside_cpu}% (top: {top or 'short-lived processes'})"
    if attempt < args.noise_retries:
        noise["rejected"] = True
        print(f"{label}; rejected, re-running ({attempt + 1}/{args.noise_retries})", flush=True)
        return True
    noise["retries_exhausted"] = True
    record["notes"].append(f"noise guard: kept after {args.noise_retries} re-runs, still over threshold")
    print(f"{label}; KEPT after {args.noise_retries} re-runs (flagged retries_exhausted)", flush=True)
    return False


def report(record: dict) -> None:
    rate = record["throughput"]["goodput_bytes_per_s"]
    res = record.get("resources") or {}
    print(f"[{record['scenario']['name']}] {record['client']['name']:<24} {record['client']['policy']:<9} "
          f"round {record['round']}{' (warm-up)' if record['warmup'] else ''}: {record['status']}"
          + (f"  {rate / 2**20:8.1f} MiB/s  total {record['timing']['total_s']:.2f}s" if rate else "")
          + (f"  cpu {res.get('cpu_seconds', 0):.1f}s  peak {res.get('peak_tree_wset_bytes', 0) / 2**20:.0f} MiB" if res else "")
          + (f"  -- {record['error']}" if record.get("error") else ""), flush=True)

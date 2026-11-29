"""Benchmark runner: scenarios x clients x trials, interleaved and randomized.

Examples (run from benchmark):
  python -m harness.runner --scenario smoke --client mossdl
  python -m harness.runner --scenario lan-1g-single --scenario many-100x10m \
      --client mossdl --client motrix --client jdownloader --policy both \
      --opt jdownloader.jd_home="C:/Users/me/AppData/Local/JDownloader 2.0" --opt jdownloader.confirmed=1
  python -m harness.runner --scenario public-cdn --client mossdl \
      --public-url https://example.org/file.iso --public-sha256 <hex> --public-size 3303444480

Every trial appends one record to results/<run_id>.jsonl; the environment is
saved once to results/<run_id>.env.json. Aggregate with harness.aggregate. Live progress
goes to results/<run_id>.events.jsonl. --adaptive stops measuring a client once its median
is known well enough; --resume continues an interrupted run (METHODOLOGY sections 4, 8).
"""

from __future__ import annotations

import argparse
import json
import random
import shutil
import tempfile
import time
from pathlib import Path

from . import adapters, env, isolation, resume, schema, scenarios, stopping
from .adapters.base import Unavailable
from .estimate import Estimator
from .events import EventLog
from .progress import Cell, Plan, clock, summary_table
from .rounds import policies_of, run_scenario

RESULTS = Path(__file__).resolve().parents[1] / "results"


def parse_options(pairs: list[str]) -> dict[str, dict]:
    options: dict[str, dict] = {}
    for pair in pairs:
        key, _, value = pair.partition("=")
        client, _, name = key.partition(".")
        if not name:
            raise SystemExit(f"--opt expects client.key=value, got {pair!r}")
        options.setdefault(client, {})[name] = value
    return options


def redact(pair: str) -> str:
    """An --opt pair that is safe to show on a dashboard."""
    key, _, _value = pair.partition("=")
    return f"{key}=<redacted>" if any(w in key.lower() for w in ("secret", "key", "token", "password")) else pair


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--scenario", action="append", required=True)
    parser.add_argument("--client", action="append", required=True, choices=sorted(adapters.REGISTRY))
    parser.add_argument("--policy", choices=("defaults", "equalized", "both"), default="defaults")
    parser.add_argument("--connections", type=int, default=8, help="per-file connections under 'equalized'")
    parser.add_argument("--concurrent", type=int, default=4, help="concurrent downloads under 'equalized'")
    parser.add_argument("--trials", type=int, default=0, help="override the scenario's trial count")
    parser.add_argument("--warmup", type=int, default=1, help="discarded warm-up rounds per policy")
    parser.add_argument("--server-url", default=None, help="use an external harness server (LAN runs)")
    parser.add_argument("--work-dir", default=str(Path(tempfile.gettempdir()) / "mossdl-bench"))
    parser.add_argument("--out-dir", default=str(RESULTS))
    parser.add_argument("--run-id", default=None, help="default: the current time, YYYYmmdd-HHMMSS")
    parser.add_argument("--opt", action="append", default=[], help="client.key=value adapter option")
    parser.add_argument("--public-url"), parser.add_argument("--public-sha256"), parser.add_argument("--public-size")
    parser.add_argument("--sample-interval", type=float, default=0.25)
    parser.add_argument("--seed", type=int, default=20260925, help="client-order shuffle seed")
    parser.add_argument("--keep-failed", action="store_true", help="keep downloaded files of failed trials")
    smart = parser.add_argument_group("adaptive trials, resume and planning (METHODOLOGY sections 4 and 8)")
    smart.add_argument("--adaptive", action="store_true",
                       help="add rounds per client only until the CI of the median total time is narrow enough; "
                            "--trials is then the minimum (at least 3)")
    smart.add_argument("--max-trials", type=int, default=5, help="--adaptive: most measured rounds per client")
    smart.add_argument("--ci-target", type=float, default=0.05,
                       help="--adaptive: stop at a CI half-width of this fraction of the median")
    smart.add_argument("--slow-cap", type=float, default=None, metavar="SECONDS",
                       help="--adaptive: a client whose median is above this stops at the minimum, flagged 'capped'")
    smart.add_argument("--resume", action="store_true",
                       help="continue --run-id: skip trials already recorded as ok; refused if parameters differ")
    smart.add_argument("--plan-only", action="store_true", help="print the plan and time estimate, run nothing")
    group = parser.add_argument_group("isolation and noise (METHODOLOGY section 5)")
    group.add_argument("--desktop", nargs="?", const="MossDLBench", default=None,
                       help="start clients on this hidden desktop (default name MossDLBench)")
    group.add_argument("--priority", choices=("below_normal", "normal", "above_normal", "high"),
                       help="priority class of every launched client tree")
    group.add_argument("--cpus", help="logical CPUs for launched client trees, e.g. 4-15")
    group.add_argument("--harness-priority", choices=("below_normal", "normal", "above_normal", "high"),
                       help="priority class of the harness process (runner, sampler, in-process server)")
    group.add_argument("--harness-cpus", help="logical CPUs for the harness process, e.g. 2-3")
    group.add_argument("--manage-apps", action="store_true",
                       help="start resident apps (Motrix, AB DM, Mister DM, aria2) through the isolation "
                            "layer if not running, and close them at the end")
    group.add_argument("--max-outside-cpu", type=float, default=None,
                       help="re-run a measured trial when processes outside the benchmark used more than "
                            "this %% of the machine's CPU on average (default: record only)")
    group.add_argument("--noise-retries", type=int, default=2, help="re-runs per trial for --max-outside-cpu")
    args = parser.parse_args(argv)
    if args.resume and (not args.run_id or args.plan_only):
        parser.error("--resume needs --run-id, and cannot be combined with --plan-only")
    if args.slow_cap is not None and not args.adaptive:
        parser.error("--slow-cap only applies with --adaptive")
    if not 0 < args.ci_target < 1 or args.max_trials < 1:
        parser.error("--ci-target must be between 0 and 1, and --max-trials at least 1")
    args.run_id = args.run_id or time.strftime("%Y%m%d-%H%M%S")
    if args.plan_only:
        modes = {name: getattr(adapters.create(name, parse_options(args.opt).get(name)), "mode", None)
                 for name in dict.fromkeys(args.client)}
        make_plan(args, load_scenarios(args), modes, {}, []).print_plan()
        return 0
    isolation.configure(desktop=args.desktop, priority=args.priority, cpus=args.cpus,
                        harness_priority=args.harness_priority, harness_cpus=args.harness_cpus)
    try:
        return _run(args, {action.dest: action.default for action in parser._actions})
    finally:
        ended = isolation.close()
        if ended:
            print(f"[isolation] ended {len(ended)} leftover launched process(es): {ended}", flush=True)


def load_scenarios(args) -> list:
    return [scenarios.get(name, public_url=args.public_url, public_sha256=args.public_sha256,
                          public_size=args.public_size) for name in dict.fromkeys(args.scenario)]


def make_plan(args, scenario_list: list, modes: dict, unavailable: dict, records: list[dict]) -> Plan:
    cells = [Cell(scenario, policy, client, mode, stopping.rule_for(scenario, args), args.warmup,
                  unavailable=unavailable.get(client))
             for scenario in scenario_list for policy in policies_of(args) for client, mode in modes.items()]
    by_key = {(c.scenario.name, c.policy, c.client): c for c in cells}
    for record in records:  # resumed
        by_key[record["scenario"]["name"], record["client"]["policy"], record["client"]["adapter"]].take(record)
    return Plan(cells, Estimator({RESULTS, Path(args.out_dir)}), args.connections)


def start_clients(args, clients: dict) -> None:
    """Fill ``clients`` as it goes, so a failure half-way still shuts the started ones down."""
    options = parse_options(args.opt)
    for name in dict.fromkeys(args.client):
        adapter = clients[name] = adapters.create(name, options.get(name))
        try:
            # Never drive an installed GUI app until the operator has configured it
            # (METHODOLOGY section 5) and said so.
            if name not in ("mossdl", "aria2") and not adapter.options.get("confirmed"):
                raise Unavailable(f"{adapter.display_name}: pass --opt {name}.confirmed=1 after configuring it")
            if args.manage_apps and hasattr(adapter, "ensure_running"):
                adapter._hosting = adapter.ensure_running()
            adapter.check()
        except Unavailable as exc:
            adapter._unavailable = str(exc)  # recorded as 'unsupported' in every scenario
            print(f"[{name}] unavailable: {exc}")


def save_environment(args, out_dir: Path, resumed: bool, dropped: bytes) -> None:
    environment = env.capture(Path(args.work_dir) if Path(args.work_dir).exists() else Path(tempfile.gettempdir()))
    environment["argv"] = vars(args)
    environment["isolation"] = isolation.settings()
    path = out_dir / f"{args.run_id}.env.json"
    if resumed:
        path = resume.environment_path(out_dir, args.run_id)
        environment["dropped_partial_line"] = dropped.decode("utf-8", "replace") or None
    path.write_text(json.dumps(environment, indent=2, default=str), encoding="utf-8")


def _run(args, defaults: dict) -> int:
    began = time.time()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{args.run_id}.jsonl"
    scenario_list = load_scenarios(args)
    events = EventLog(out_dir / f"{args.run_id}.events.jsonl")
    clients: dict = {}
    plan, completed = None, False
    try:
        records, dropped = [], b""
        if args.resume:
            records, dropped = resume.load(out, args, parse_options, defaults)
            resume.check_scenarios(records, scenario_list)
        elif out.exists():
            print(f"[plan] {out.name} already exists: appending a second run to it (use --resume to continue it)",
                  flush=True)
        resumed = args.resume and (out_dir / f"{args.run_id}.env.json").exists()
        start_clients(args, clients)
        resume.check_versions(records, clients)
        save_environment(args, out_dir, resumed, dropped)
        unavailable = {n: a._unavailable for n, a in clients.items() if getattr(a, "_unavailable", None)}
        plan = make_plan(args, scenario_list, {n: getattr(a, "mode", None) for n, a in clients.items()},
                         unavailable, records)
        plan.print_plan()
        events.emit("plan", run_id=args.run_id, total_trials=plan.total(), est_seconds=round(plan.eta_s(), 1),
                    scenarios=[s.name for s in scenario_list], clients=list(clients), policies=policies_of(args),
                    args={**vars(args), "opt": [redact(pair) for pair in args.opt]})
        for name, reason in unavailable.items():
            events.emit("client_unavailable", client=name, reason=reason)
        rng = random.Random(args.seed)
        for scenario in scenario_list:
            run_scenario(scenario, args, clients, out, rng, plan, events)
        completed = True
    except resume.Refused as exc:
        events.emit("resume_refused", run_id=args.run_id, reasons=exc.reasons)
        print("[resume] refused:\n  " + "\n  ".join(exc.reasons), flush=True)
        return 2
    finally:
        try:
            for adapter in clients.values():
                if hasattr(adapter, "shutdown"):
                    adapter.shutdown()
        finally:
            if plan is not None:
                events.emit("run_end", run_id=args.run_id, duration_s=round(time.time() - began, 1),
                            results_path=str(out), totals=plan.totals(), completed=completed)
            events.close()
    if out.exists():
        print(summary_table(schema.load([out])))
    print(f"[plan] finished in {clock(time.time() - began)}: "
          + ", ".join(f"{value} {key}" for key, value in plan.totals().items() if value), flush=True)
    print(f"results: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

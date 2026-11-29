"""Run bookkeeping: what each cell still needs, the plan/ETA, and the final summary."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from . import aggregate, stopping


@dataclass
class Cell:
    """One (scenario, policy, client) combination. Rounds below ``warmup`` are warm-ups."""
    scenario: object
    policy: str
    client: str
    mode: str | None
    rule: stopping.Rule
    warmup: int
    unavailable: str | None = None                        # why no trial can run
    unsupported_recorded: bool = False
    tried: set[int] = field(default_factory=set)          # rounds attempted by this process
    ok_rounds: set[int] = field(default_factory=set)      # rounds with a kept ok record
    rounds: set[int] = field(default_factory=set)         # measured rounds with a kept record
    totals: list[float] = field(default_factory=list)     # total_s of ok measured trials
    rejected: Counter = field(default_factory=Counter)    # round -> noise-rejected attempts so far
    stop: str | None = None

    def wants(self, index: int) -> bool:
        """Does this cell still need round ``index``? A resumed cell with measured rounds left
        repeats its warm-up: the apps were restarted, so they are cold again."""
        if self.unavailable or index in self.tried:
            return False
        if index < self.warmup:
            return self.needs_measuring()
        return not self.stop and index < self.warmup + self.rule.max_trials and index not in self.ok_rounds

    def needs_measuring(self) -> bool:
        return any(self.wants(i) for i in range(self.warmup, self.warmup + self.rule.max_trials))

    def take(self, record: dict) -> None:
        """Account for a record, from this process or from the file being resumed."""
        index = record["round"]
        if record["status"] == "unsupported":
            self.unsupported_recorded = True
            return
        if (record.get("noise") or {}).get("rejected"):
            self.rejected[index] += 1
            return
        if record["status"] == "ok":
            self.ok_rounds.add(index)
        if record["warmup"]:
            return
        self.rounds.add(index)
        if record["status"] == "ok" and record["timing"]["total_s"] is not None:
            self.totals.append(record["timing"]["total_s"])
        n_ok = sum(1 for i in self.ok_rounds if i >= self.warmup)
        self.stop = self.rule.decide(len(self.rounds), n_ok, self.totals)

    def adaptive_note(self) -> dict:
        return {"stop": self.stop, "ci_half_width_rel": stopping.half_width(self.totals),
                "ci_target": self.rule.ci_target, "min_trials": self.rule.min_trials,
                "max_trials": self.rule.max_trials, "slow_cap_s": self.rule.slow_cap_s}


class Plan:
    """Every cell of the run, plus counters. ``cells`` is keyed (scenario, policy, client)."""

    def __init__(self, cells: list[Cell], estimator, connections: int) -> None:
        self.cells = {(c.scenario.name, c.policy, c.client): c for c in cells}
        self.estimator, self.connections = estimator, connections
        self.resumed = sum(len(c.ok_rounds) for c in cells)
        self.finished = self.resumed  # resumed trials count as done
        self.counts: Counter = Counter()

    def trial_s(self, cell: Cell) -> float:
        return self.estimator.trial_s(cell, self.connections)

    def left(self, cell: Cell) -> int:
        planned = cell.warmup + self.estimator.rounds(cell)
        return sum(1 for index in range(planned) if cell.wants(index))

    def total(self) -> int:
        return self.finished + sum(self.left(c) for c in self.cells.values())

    def eta_s(self) -> float:
        return sum(self.left(c) * self.trial_s(c) for c in self.cells.values())

    def note(self, record: dict) -> None:
        """Count a record written by this process."""
        noise = record.get("noise") or {}
        self.counts["records"] += 1
        self.counts[record["status"]] += 1
        self.counts["warmup"] += bool(record["warmup"] and record["status"] != "unsupported")
        self.counts["noise_rejected"] += bool(noise.get("rejected"))
        self.counts["noise_kept_over"] += bool(noise.get("retries_exhausted"))

    def totals(self) -> dict:
        keys = ("records", "ok", "failed", "timeout", "error", "unsupported", "warmup", "noise_rejected",
                "noise_kept_over")
        return {**{key: self.counts[key] for key in keys}, "resumed": self.resumed,
                "capped": sum(1 for c in self.cells.values() if c.stop == "capped")}

    def print_plan(self) -> None:
        done = f", {self.resumed} already recorded" if self.resumed else ""
        print(f"[plan] {self.total()} trials{done}; estimated {clock(self.eta_s())} for the rest", flush=True)
        for name, policy in dict.fromkeys((c.scenario.name, c.policy) for c in self.cells.values()):
            group = [c for c in self.cells.values() if (c.scenario.name, c.policy) == (name, policy)]
            seconds = sum(self.left(c) * self.trial_s(c) for c in group)
            slowest = sorted(group, key=lambda c: -self.left(c) * self.trial_s(c))[:3]
            detail = ", ".join(f"{c.client} {self.left(c)} x {self.trial_s(c):.0f}s" for c in slowest if self.left(c))
            print(f"[plan]   {name:<20} {policy:<9} {sum(map(self.left, group)):>4} trials  {clock(seconds):>8}"
                  f"  ({detail or 'nothing left'})", flush=True)


def clock(seconds: float) -> str:
    minutes, secs = divmod(int(seconds + 0.5), 60)
    return f"{minutes // 60}h{minutes % 60:02d}m" if minutes >= 60 else f"{minutes}m{secs:02d}s"


def summary_table(records: list[dict]) -> str:
    lines = [f"{'scenario':<20} {'policy':<9} {'client':<24} {'ok/n':>6} {'rej':>3} {'total s':>9} {'CI95 +/-':>9} "
             f"{'MiB/s':>8}  stop/status"]
    for row in aggregate.summarize(records):
        median, low = row.get("total_s_median"), row.get("total_s_ci95_lo")
        width = "" if low is None or not median else f"{(row['total_s_ci95_hi'] - low) / 2 / median:.1%}"
        rate = row.get("goodput_mib_s_median")
        ok = f"{row['n_ok']}/{row['n']}"
        lines.append(f"{row['scenario']:<20} {row['policy']:<9} {row['client']:<24.24} {ok:>6} "
                     f"{row['n_noise_rejected']:>3} {'' if median is None else f'{median:.2f}':>9} {width:>9} "
                     f"{'' if rate is None else f'{rate:.1f}':>8}  {row.get('stop') or row.get('statuses', '')}")
    return "\n".join(lines)

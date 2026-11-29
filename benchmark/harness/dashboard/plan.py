"""What a run intends to do, which trial comes next, and how long is left."""

from __future__ import annotations

import random
from statistics import mean

from .. import scenarios

Key = tuple  # (scenario, policy, client, round)


class Plan:
    """Trials of a run in runner order: scenario > policy > round > (shuffled) client."""

    def __init__(self, scenario_names: list[str], clients: list[str], policies: list[str],
                 trials: int, warmup: int, seed: int | None, adaptive_max: int | None = None) -> None:
        self.scenarios, self.clients, self.policies = scenario_names, clients, policies
        self.trials, self.warmup, self.seed = trials, warmup, seed
        self.adaptive_max = adaptive_max  # most measured rounds when the runner decides (--adaptive)
        self.units = [(s, p, r) for s in scenario_names for p in policies for r in range(self.rounds(s))]

    @classmethod
    def from_args(cls, args: dict) -> "Plan":
        """From runner arguments (env.json argv or the plan event's args)."""
        policies = ["defaults", "equalized"] if args.get("policy") == "both" else [args.get("policy") or "defaults"]
        return cls(list(args.get("scenario") or []), list(dict.fromkeys(args.get("client") or [])), policies,
                   int(args.get("trials") or 0), int(args.get("warmup", 1)), args.get("seed"),
                   int(args.get("max_trials") or 5) if args.get("adaptive") else None)

    def rounds(self, scenario: str) -> int:
        if self.adaptive_max:
            return self.warmup + max(3, self.trials, self.adaptive_max)
        known = scenarios.catalogue().get(scenario)
        return self.warmup + (self.trials or (known.trials if known else 0))

    def keys(self) -> list[Key]:
        return [(s, p, c, r) for s, p, r in self.units for c in self.clients]

    def shuffled(self) -> list[Key]:
        """The runner's client order, reproduced from its seed (runner.run_scenario)."""
        rng, out = random.Random(self.seed), []
        for s, p, r in self.units:
            order = list(self.clients)
            rng.shuffle(order)
            out += [(s, p, c, r) for c in order]
        return out

    def to_dict(self) -> dict:
        return {"scenarios": self.scenarios, "clients": self.clients, "policies": self.policies,
                "trials": self.trials, "warmup": self.warmup, "rounds": {s: self.rounds(s) for s in self.scenarios}}


def infer_current(plan: Plan, done_order: list[Key], skipped: set[tuple]) -> Key | None:
    """The trial running now, if every finished trial matches the runner's seeded order so far."""
    expected = [k for k in plan.shuffled() if k[:3] not in skipped]
    if expected[:len(done_order)] != done_order or len(done_order) >= len(expected):
        return None
    return expected[len(done_order)]


def eta(plan: Plan, done: set[Key], skipped: set[tuple], trials: list[dict], wall_s: float | None) -> dict | None:
    """Seconds left from observed durations (runs without events); ``basis`` says if it extrapolates."""
    remaining = [k for k in plan.keys() if k not in done and k[:3] not in skipped]
    if not remaining:
        return {"seconds": 0, "basis": "measured"}
    seen: dict[tuple, list[float]] = {}
    for t in trials:
        if t["duration_s"]:
            seen.setdefault((t["scenario"], t["client"]), []).append(t["duration_s"])
            seen.setdefault((t["scenario"],), []).append(t["duration_s"])
            seen.setdefault((), []).append(t["duration_s"])
    if not seen:
        return None
    busy = sum(seen.get((), []))
    overhead = min(5.0, max(1.0, wall_s / busy)) if wall_s and busy else 1.0  # set-up, verification, re-runs
    total, guessed = 0.0, 0
    for scenario, _policy, client, _round in remaining:
        exact = seen.get((scenario, client)) or seen.get((scenario,))
        if exact:
            total += mean(exact) * overhead
        else:
            guessed += 1
            total += mean(seen[()]) * overhead
    return {"seconds": total, "basis": "rough" if guessed else "measured"}


def unfinished(plan: Plan, done: set[Key], skipped: set[tuple]) -> dict[tuple, int]:
    """(scenario, policy) -> number of planned trials still missing; complete ones are left out."""
    missing: dict[tuple, int] = {}
    for key in plan.keys():
        if key not in done and key[:3] not in skipped:
            missing[key[:2]] = missing.get(key[:2], 0) + 1
    return missing

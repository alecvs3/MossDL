"""When is a (scenario, policy, client) cell measured well enough? METHODOLOGY section 4.

Fixed mode runs a set number of rounds. Adaptive mode stops a cell at the first of:

  ci          >= min_trials ok trials and the CI of the median total time has a half-width
              <= ci_target x median. The interval is ``aggregate.bootstrap_median_ci``:
              exactly the one that gets published.
  capped      min_trials rounds measured and the median is above ``slow_cap_s``
  failing     min_trials rounds measured and none succeeded
  no-metric   min_trials rounds measured and the scenario has no total time (idle)
  max         max_trials rounds measured
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass

from .aggregate import bootstrap_median_ci


@dataclass(frozen=True)
class Rule:
    adaptive: bool
    min_trials: int
    max_trials: int
    ci_target: float = 0.05
    slow_cap_s: float | None = None

    def decide(self, rounds: int, n_ok: int, totals: list[float]) -> str | None:
        """Stop reason, or None to keep measuring. Always None in fixed mode."""
        if not self.adaptive:
            return None
        if rounds >= self.min_trials:
            if n_ok == 0:
                return "failing"
            if not totals:
                return "no-metric"
            width = half_width(totals)
            if n_ok >= self.min_trials and width is not None and width <= self.ci_target:
                return "ci"
            if self.slow_cap_s is not None and statistics.median(totals) > self.slow_cap_s:
                return "capped"
        return "max" if rounds >= self.max_trials else None


def rule_for(scenario, args) -> Rule:
    if not args.adaptive:
        trials = args.trials or scenario.trials
        return Rule(False, trials, trials)
    minimum = max(3, args.trials or 3)  # below 3 there is no interval to judge
    return Rule(True, minimum, max(minimum, args.max_trials), args.ci_target, args.slow_cap)


def half_width(totals: list[float]) -> float | None:
    """CI half-width of the median, relative to the median; None below 3 trials."""
    ci = bootstrap_median_ci(totals)
    median = statistics.median(totals) if totals else 0
    return None if ci is None or not median else (ci[1] - ci[0]) / 2 / median

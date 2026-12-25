"""Dimensions, constraints and the seeded pairwise case generator.

`register()` is the plug-in point: a new model or a request field adds its value
here (or marks one available) without touching the generator.
"""
from __future__ import annotations

import itertools
import random
from dataclasses import dataclass

from .pages import GATES, PAGE_TYPES

SEED = 20260722
DIMENSIONS: dict[str, tuple[str, ...]] = {
    "page": PAGE_TYPES,
    "gate": GATES,
    "connection": ("direct", "http_proxy", "socks5", "vpn"),
    "browser": ("none", "clearcote", "camoufox"),
    "model": ("today", "full", "simple", "slow", "crashing"),
    "request": ("blank", "clear", "vague", "version_gone"),
    "plugin": ("none", "works", "fails", "takeover"),
    "autosolve": ("on", "off"),
    "signin": ("none", "saved"),
}
FULL_TRIPLE = ("gate", "plugin", "connection")

UNAVAILABLE: dict[tuple[str, str], str] = {
    ("connection", "vpn"): "wg-test-peer only serves its own /small and /bulk on test.internal; "
                           "it cannot forward to the matrix site, so no real end-to-end VPN path exists",
    **{("model", v): "the engine has no such model to select" for v in ("full", "slow")},
}

# The "baseline" suite is the app without a request; "request" turns general.exploreRequest on.
SUITES = {
    "baseline": {"model": ["today"], "request": ["blank"],
                 "page": [p for p in PAGE_TYPES if p not in ("detour", "latest")]},
    "request": {"model": ["simple", "crashing"], "request": ["blank", "clear", "vague", "version_gone"]},
}

NEEDS_JS_PAGES = {"icon", "three_click", "swap", "late"}
NEEDS_JS_GATES = {"countdown", "interstitial"}


def _plugin_reaches_file(case: dict) -> bool:
    """The test plugin's API skips JavaScript, but not a login or a block."""
    return case["plugin"] in ("works", "takeover") and case.get("gate") not in ("login", "blocked")


def register(dimension: str, value: str, reason_unavailable: str | None = None) -> None:
    if value not in DIMENSIONS[dimension]:
        DIMENSIONS[dimension] = (*DIMENSIONS[dimension], value)
    if reason_unavailable:
        UNAVAILABLE[(dimension, value)] = reason_unavailable
    else:
        UNAVAILABLE.pop((dimension, value), None)


@dataclass(frozen=True)
class Constraint:
    keys: tuple[str, ...]
    violates: object
    reason: str

    def broken_by(self, case: dict) -> bool:
        return all(k in case for k in self.keys) and bool(self.violates(case))


CONSTRAINTS = [
    Constraint(("plugin", "page"), lambda c: c["plugin"] == "takeover" and c["page"] not in ("two_click", "three_click", "detour"),
               "plugin takeover midway needs a route with an intermediate page"),
    Constraint(("signin", "gate"), lambda c: c["signin"] == "saved" and c["gate"] != "login",
               "a saved sign-in only differs from none behind a login gate"),
    Constraint(("browser", "page", "gate", "plugin"),
               lambda c: c["browser"] == "none" and c["page"] in NEEDS_JS_PAGES and not _plugin_reaches_file(c),
               "page needs JavaScript; no browser and no working plugin leaves no way to the file"),
    Constraint(("browser", "gate", "plugin"),
               lambda c: c["browser"] == "none" and c["gate"] in NEEDS_JS_GATES and not _plugin_reaches_file(c),
               "countdown/ad gate needs JavaScript; no browser and no working plugin"),
    Constraint(("model", "request"), lambda c: c["model"] == "today" and c["request"] != "blank",
               "with the setting off a request is ignored"),
    Constraint(("model", "request"), lambda c: c["model"] == "crashing" and c["request"] == "blank",
               "a blank request never reaches the picker, so its crash cannot be seen"),
]


def violations(case: dict) -> list[str]:
    return [c.reason for c in CONSTRAINTS if c.broken_by(case)]


def available(dimensions=None) -> dict[str, list[str]]:
    dims = dimensions or DIMENSIONS
    return {k: [v for v in values if (k, v) not in UNAVAILABLE] for k, values in dims.items()}


def suite_dims(suite: str) -> dict[str, list[str]]:
    dims = available()
    return {k: [x for x in v if x in SUITES[suite][k]] if k in SUITES[suite] else v for k, v in dims.items()}


def case_id(case: dict) -> str:
    return "~".join(str(case[k]) for k in DIMENSIONS)


def valid_universe(dims: dict[str, list[str]]):
    keys = list(dims)
    valid, dropped = [], {}
    for combo in itertools.product(*(dims[k] for k in keys)):
        case = dict(zip(keys, combo))
        reasons = violations(case)
        if reasons:
            dropped[reasons[0]] = dropped.get(reasons[0], 0) + 1
        else:
            valid.append(case)
    return valid, dropped


def _targets(case: dict, keys, suite: str) -> set:
    found = {((a, case[a]), (b, case[b])) for a, b in itertools.combinations(keys, 2)}
    full = suite == "baseline" or (case.get("request") == "clear" and case.get("model") == "simple")
    if full and all(k in case for k in FULL_TRIPLE):
        found.add(tuple((k, case[k]) for k in FULL_TRIPLE))
    return found


def generate(seed: int = SEED, dims: dict[str, list[str]] | None = None, suite: str = "baseline"):
    """Greedy cover of every possible pair plus every gate x plugin x connection
    (in the request suite, every one of those with a clear request).

    Returns (cases, dropped_counts, universe_size).
    """
    dims = dims or suite_dims(suite)
    keys = list(dims)
    valid, dropped = valid_universe(dims)
    rng = random.Random(seed)
    rng.shuffle(valid)
    target_of = [_targets(c, keys, suite) for c in valid]
    uncovered = set().union(*target_of) if target_of else set()
    cases = []
    while uncovered:
        best = max(range(len(valid)), key=lambda i: len(target_of[i] & uncovered))
        uncovered -= target_of[best]
        cases.append(valid[best])
    return cases, dropped, len(valid) + sum(dropped.values())

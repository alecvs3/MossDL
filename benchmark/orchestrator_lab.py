"""Deterministic offline experiment for choosing range counts at extent boundaries."""

from dataclasses import dataclass
from itertools import product
from math import exp, log
from random import Random
from statistics import mean, median
from time import perf_counter


COUNTS = (1, 2, 4)
MODELS = ((8, 32), (16, 16), (5, 10), (4, 16))
EXTENT = 4  # MiB


def rates(flow, shared):
    return tuple(min(flow * n, shared) for n in COUNTS)


MODEL_RATES = tuple(rates(*params) for params in MODELS)
PRIOR = (0.25,) * len(MODELS)


@dataclass(frozen=True)
class Case:
    family: str
    setup: float
    trace: tuple


def cases(seed, repeats):
    rng = Random(seed)
    for _ in range(repeats):
        for family in ("flow", "shared", "knee", "switch", "unseen", "short"):
            length = rng.choice((6, 12, 24)) if family != "short" else rng.choice((1, 2, 3))
            switch = rng.randrange(1, length) if length > 1 else length
            start = rng.randrange(4)
            scale = rng.uniform(0.85, 1.15)
            trace = []
            for t in range(length):
                if family == "unseen":
                    base = rates(7, 17)
                else:
                    mode = {"flow": 0, "shared": 1, "knee": 2}.get(family, start)
                    if family == "switch" and t >= switch:
                        mode = (mode + 1) % len(MODELS)
                    base = MODEL_RATES[mode]
                jitter = scale * rng.uniform(0.92, 1.08)
                trace.append(tuple(rate * jitter for rate in base))
            yield Case(family, rng.choice((0.02, 0.08, 0.25)), tuple(trace))


def setup_cost(previous, action, setup):
    # Serial-equivalent start cost in seconds per newly opened permit.
    return max(0, action - previous) * setup


def oracle(case):
    future = dict.fromkeys(COUNTS, 0.0)
    for row in reversed(case.trace):
        future = {
            prev: min(setup_cost(prev, n, case.setup) + EXTENT / rate + future[n]
                      for n, rate in zip(COUNTS, row))
            for prev in (0, *COUNTS)
        }
    return future[0]


def update(weights, index, observed, hazard):
    likelihood = [exp(-0.5 * (log(observed / row[index]) / 0.20) ** 2)
                  for row in MODEL_RATES]
    scores = [p * value for p, value in zip(weights, likelihood)]
    total = sum(scores)
    if total == 0:
        return PRIOR
    return tuple((1 - hazard) * score / total + hazard * prior
                 for score, prior in zip(scores, PRIOR))


def choose(weights, previous, remaining, setup, horizon):
    # At the leaf, commit to the best constant action for the remaining extents.
    def cost(index):
        n = COUNTS[index]
        seconds = sum(p * EXTENT / row[index] for p, row in zip(weights, MODEL_RATES))
        opening = setup_cost(previous, n, setup)
        if horizon == 1 or remaining == 1:
            return opening + remaining * seconds
        # Quadrature with one representative observation per distinct model rate.
        outcomes = {}
        for p, row in zip(weights, MODEL_RATES):
            outcomes[row[index]] = outcomes.get(row[index], 0.0) + p
        tail = 0.0
        for observation, probability in outcomes.items():
            posterior = update(weights, index, observation, HAZARD)
            _, value = choose(posterior, n, remaining - 1, setup, horizon - 1)
            tail += probability * value
        return opening + seconds + tail

    value, action = min((cost(index), n) for index, n in enumerate(COUNTS))
    return action, value


HAZARD = 0.04


def run(case, policy):
    previous = 0
    weights = PRIOR
    elapsed = 0.0
    openings = 0
    challenged = False
    reference_rate = None
    preferred = None
    for t, row in enumerate(case.trace):
        if policy.startswith("fixed"):
            n = int(policy[-1])
        elif policy.startswith("size") or policy == "challenge":
            # Use only initial size and setup for a fixed choice throughout.
            threshold = 128 if policy == "challenge" else int(policy[4:])
            n = 2 if EXTENT * len(case.trace) <= threshold * case.setup else 4
            if preferred is not None:
                n = preferred
        else:
            n, _ = choose(weights, previous, len(case.trace) - t, case.setup, int(policy[-1]))
        index = COUNTS.index(n)
        elapsed += setup_cost(previous, n, case.setup) + EXTENT / row[index]
        openings += max(0, n - previous)
        weights = update(weights, index, row[index], HAZARD)
        if policy == "challenge":
            observed = row[index]
            if reference_rate is not None:
                preferred = 2 if observed > 1.1 * reference_rate else 4
                reference_rate = None
            elif n == 4 and not challenged and observed < 0.8 * min(r[index] for r in MODEL_RATES):
                challenged = True
                reference_rate = observed
                preferred = 2
        previous = n
    return elapsed, openings


def self_check():
    for case in cases(7, 1):
        short = Case(case.family, case.setup, case.trace[:4])
        solutions = []
        for actions in product(COUNTS, repeat=len(short.trace)):
            previous = 0
            elapsed = 0.0
            for n, row in zip(actions, short.trace):
                elapsed += setup_cost(previous, n, short.setup) + EXTENT / row[COUNTS.index(n)]
                previous = n
            solutions.append(elapsed)
        assert abs(oracle(short) - min(solutions)) < 1e-9


def evaluate(seed, repeats, policies):
    results = {policy: [] for policy in policies}
    for case in cases(seed, repeats):
        best = oracle(case)
        for policy in policies:
            elapsed, opened = run(case, policy)
            assert elapsed >= best - 1e-9
            results[policy].append((case.family, elapsed / best - 1, opened))
    return results


def describe(values):
    gaps = sorted(gap * 100 for _, gap, _ in values)
    return (f"mean {mean(gaps):5.2f}%  p95 {gaps[(95 * len(gaps) + 99) // 100 - 1]:5.2f}%"
            f"  openings {mean(row[2] for row in values):4.2f}")


def allocation_check():
    """Price one extra permit by the weighted drain time it saves."""
    rng = Random(913)
    excess = []
    for _ in range(300):
        jobs = rng.randint(2, 4)
        permits = rng.randint(jobs, jobs * 4)
        costs = []
        for _job in range(jobs):
            size, weight = rng.uniform(1, 128), rng.choice((1, 2, 4))
            flow, shared = rng.uniform(2, 15), rng.uniform(8, 48)
            costs.append([weight * size / min(k * flow, shared) for k in range(1, 5)])
        def objective(allocation):
            return sum(cost[k - 1] for cost, k in zip(costs, allocation))
        allocation = [1] * jobs
        for _permit in range(permits - jobs):
            gain, slot = max((cost[k - 1] - cost[k], i)
                             for i, (cost, k) in enumerate(zip(costs, allocation)) if k < 4)
            if gain <= 0:
                break
            allocation[slot] += 1
        exact = min(objective(v) for v in product(range(1, 5), repeat=jobs) if sum(v) <= permits)
        assert abs(exact - objective(allocation)) < 1e-9
        equal = [permits // jobs + int(i < permits % jobs) for i in range(jobs)]
        excess.append(100 * (objective(equal) / exact - 1))
    print("allocation: 300 exact matches; equal-split mean excess %", round(mean(excess), 2))


if __name__ == "__main__":
    self_check()
    allocation_check()
    policies = ("fixed1", "fixed2", "fixed4", "size64", "size128", "size256", "look1", "look2", "look3")
    train = evaluate(410, 6, policies)
    selected = min(policies, key=lambda p: mean(r[1] for r in train[p]))
    print("Development selection by mean relative gap:", selected)
    results = evaluate(20261128, 18, policies)
    for policy in policies:
        print(policy, describe(results[policy]))
    for family in sorted({r[0] for r in results[selected]}):
        print(family, describe([r for r in results[selected] if r[0] == family]))
    finalists = ("fixed4", "size128", "look2", "look3")
    confirmation = evaluate(728103, 36, finalists)
    for policy in finalists:
        print("confirmation", policy, describe(confirmation[policy]))
    differences = [100 * (a[1] - b[1]) for a, b in
                   zip(confirmation["size128"], confirmation["look2"])]
    rng = Random(971)
    boot = sorted(mean(rng.choices(differences, k=len(differences))) for _ in range(1000))
    print("size128 minus look2 paired mean points, bootstrap interval",
          round(mean(differences), 2), round(boot[24], 2), round(boot[974], 2))
    stress = Case("overload", 0.08, ((8, 16, 6),) * 12)
    for policy in finalists:
        print("overload", policy, "seconds", round(run(stress, policy)[0], 3))
    print("overload oracle seconds", round(oracle(stress), 3))
    print("overload challenge seconds", round(run(stress, "challenge")[0], 3))
    for policy, values in evaluate(33819, 25, ("size128", "challenge")).items():
        print("guard control", policy, describe(values))
    rng = Random(872)
    for policy in ("size128", "look2", "challenge"):
        rng.seed(872)
        gaps = []
        for _ in range(100):
            slow = rng.uniform(4, 15)
            row = (8, 16, slow)
            case = Case("overload sweep", 0.08, (row,) * 12)
            gaps.append(("overload", run(case, policy)[0] / oracle(case) - 1, 0))
        print("overload sweep", policy, "mean gap %", round(100 * mean(r[1] for r in gaps), 2))
    for horizon in (1, 2, 3):
        timings = []
        for _ in range(30):
            start = perf_counter()
            choose(PRIOR, 1, 12, 0.08, horizon)
            timings.append(1000 * (perf_counter() - start))
        print("horizon", horizon, "median decision ms", round(median(timings), 3))

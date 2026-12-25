"""Run paired SampleApp browser trials entirely on the local machine."""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import uuid
from http.client import HTTPConnection
from pathlib import Path

from engine.explore_gbdt import DEFAULT_MODEL_PATH
from scripts.data_factory import DEFAULT_FACTORY_DIR
from .browser import clearcote, collect
from .fixture import serve
from .history import History
from .policy import compatible
from .tasks import cases, verify


def direct(origin, goal):
    """Structured baseline. Accept only the fixture's own relative artifact paths."""
    if not goal["arch"]:
        return "clarify", []
    if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]+", origin):
        raise ValueError("only the local fixture is allowed")
    conn = HTTPConnection("127.0.0.1", int(origin.rsplit(":", 1)[1]), timeout=5)

    def get(path):
        conn.request("GET", path)
        response = conn.getresponse()
        data = response.read(65537)
        if response.status != 200 or len(data) > 65536:
            raise ValueError("invalid fixture response")
        return data

    try:
        for item in json.loads(get("/catalog.json")):
            if compatible(goal, "static", item["label"]):
                if not re.fullmatch(r"/files/c[0-9a-f]{24}\.zip", item["href"]):
                    raise ValueError("unexpected asset route")
                return "download", [get(item["href"])]
        return "defer", []
    finally:
        conn.close()


def trial(browser, origin, history, run_id, seed, layout, policy, goal, reference):
    attempt = history.start(run_id, goal["id"], layout, policy, "clearcote", seed)
    try:
        decision, files = collect(browser, origin, layout, policy, goal, history, attempt)
        verdict = verify(reference, decision, files)
    except BaseException:
        history.finish(attempt, "error", {"correct": False, "reason": "runner_error"})
        raise
    history.finish(attempt, decision, verdict)
    return history.replay(attempt)


def experiment(root: Path, seed: int, repeats: int):
    from .report import publish

    run_id = uuid.uuid4().hex
    folder = root / "runs" / run_id
    folder.mkdir(exist_ok=False, parents=True)
    history = History(root / "trajectories.sqlite")
    attempts, structured = [], []
    with clearcote() as browser:
        metadata = {
            "run_id": run_id, "fixture_revision": 1, "engine": "clearcote",
            "browser_version": browser.version, "viewport": [1280, 800],
            "ranker_sha256": hashlib.sha256(DEFAULT_MODEL_PATH.read_bytes()).hexdigest(),
            "seed": seed, "repeats": repeats, "partition": "development_only",
        }
        (folder / "run.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        for current in range(seed, seed + repeats):
            with serve(current) as origin:
                jobs = []
                for goal, reference in cases():
                    action, files = direct(origin, goal)
                    structured.append({"task_id": goal["id"], "seed": current,
                                       **verify(reference, action, files)})
                    for layout in ("static", "dynamic"):
                        for policy in ("blind", "goal"):
                            jobs.append((layout, policy, goal, reference))
                random.Random(current).shuffle(jobs)
                for job in jobs:
                    attempts.append(trial(browser, origin, history, run_id, current, *job))
    return folder, publish(folder, metadata, attempts, structured)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_FACTORY_DIR / "lab")
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--repeats", type=int, default=1)
    args = parser.parse_args()
    if not (1 <= args.repeats <= 100 and 0 <= args.seed < 2**31):
        parser.error("Use 1–100 repeats and a nonnegative 31-bit seed")
    folder, summary = experiment(args.root, args.seed, args.repeats)
    print(folder)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()

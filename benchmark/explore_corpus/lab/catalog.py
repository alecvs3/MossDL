"""Replay PyPI metadata on an owned UI. No package or external page is opened."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import random
import time
import uuid

from scripts.data_factory import DEFAULT_FACTORY_DIR
from scripts.data_factory.sources.pilot import generate
from .browser import clearcote, local_page, observe, _ms
from .fixture import serve_resources
from .history import History

_PAGE = b"""<!doctype html><html lang="en">
<meta charset="utf-8"><title>Release browser</title>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'self'; style-src 'unsafe-inline'">
<style>
body{font:16px system-ui;margin:24px auto;width:900px}
button{display:block;font:inherit;padding:7px;margin:4px}
</style><h1>Release browser</h1>
<main><section></section><button id="confirm" disabled>Confirm selection</button></main>
<output></output><script src="/app.js"></script></html>"""

_SCRIPT = """
const main = document.querySelector('main'), area = main.querySelector('section');
const confirmBtn = document.querySelector('#confirm');
let selected = null;
function render(stage, values, next) {
    area.replaceChildren();
    main.dataset.step = stage;
    values.forEach((label, idx) => {
        const button = document.createElement('button');
        button.textContent = label;
        button.id = stage + idx;
        button.onclick = () => next(label);
        area.appendChild(button);
    });
}
render('project', Object.keys(catalog), project => {
    render('version', Object.keys(catalog[project]), version => {
        render('asset', catalog[project][version], filename => {
            selected = filename;
            render('confirm', [], null);
            confirmBtn.disabled = false;
        });
    });
});
confirmBtn.addEventListener('click', () => {
    document.querySelector('output').textContent = selected;
    main.dataset.step = 'complete';
});
"""


def resources(records, seed):
    rng = random.Random(seed)
    catalog = {}
    for row in rng.sample(records, len(records)):
        options = row["options"]
        catalog.setdefault(row["project"], {})[row["version"]] = rng.sample(options, len(options))
    js = "const catalog = " + json.dumps(catalog) + ";\n" + _SCRIPT
    return {"/catalog": _PAGE, "/app.js": js.encode()}


def matches(goal, stage, label):
    if stage in ("project", "version"):
        return goal[stage] == label
    if stage == "asset":
        if goal["format"] == "source":
            return label.endswith(".tar.gz")
        return label.endswith("-" + goal["tag"] + ".whl")
    return stage == "confirm" and label == "Confirm selection"


def navigate(page, goal, history, attempt):
    """Observe first, commit the choice, then change the page."""
    previous = None
    for seq, expected in enumerate(("project", "version", "asset", "confirm")):
        start = time.perf_counter()
        stage, options = observe(page, previous)
        if stage != expected:
            raise ValueError("unexpected fixture state")
        for item in options:
            item["catalog_option"] = True
        hits = [item for item in options if item["visible"] and not item["disabled"]
                and matches(goal, stage, item["text"])]
        if len(hits) != 1:
            history.step(attempt, seq, stage, options, None, "defer", _ms(start))
            history.transition(attempt, seq, "defer", 0)
            return None
        chosen = hits[0]["id"]
        action = "select" if stage == "confirm" else "click"
        history.step(attempt, seq, stage, options, chosen, action, _ms(start))
        start = time.perf_counter()
        try:
            page.locator(f'main[data-step="{stage}"] #{chosen}').click()
            page.locator(f'main[data-step="{stage}"]').wait_for(state="detached")
        except Exception:
            history.transition(attempt, seq, "error", _ms(start))
            raise
        history.transition(attempt, seq, "select" if action == "select" else "changed", _ms(start))
        previous = {item["id"]: item for item in options}
    return page.locator("output").inner_text()


def run(root: Path, seed: int, revision: str):
    # Re-derive projections from pinned source bytes before every run.
    qualification = generate(root, revision)
    if not qualification["selection_tasks"]:
        raise ValueError("no qualified tasks")
    dataset = root / "datasets" / revision
    records, requests, keys = [
        json.loads((dataset / (name + ".json")).read_text(encoding="utf-8"))
        for name in ("catalog", "requests", "verifier_only")
    ]
    run_id = uuid.uuid4().hex
    folder = root / "runs" / run_id
    folder.mkdir(parents=True)
    history = History(root / "trajectories.sqlite")
    counts = Counter()
    attempts = []
    with serve_resources(resources(records, seed)) as origin, clearcote() as browser:
        for task in requests:
            attempt = history.start(run_id, task["id"], "catalog", "typed", "clearcote", seed)
            try:
                with local_page(browser, origin) as page:
                    page.goto(origin + "/catalog")
                    selected = navigate(page, task["goal"], history, attempt)
                correct = selected == keys[task["id"]]["name"]
                reason = "selection_match" if correct else ("no_unique_choice" if not selected else "mismatch")
            except BaseException:
                history.finish(attempt, "error", {"correct": False, "reason": "runner_error"})
                raise
            history.finish(attempt, "select" if selected else "defer", {"correct": correct, "reason": reason})
            replay = history.replay(attempt)
            attempts.append(attempt)
            counts[reason] += 1
            for step in replay["steps"]:
                counts["observations"] += 1
                counts["options"] += len(step["candidates"])
                counts["became_enabled"] += sum(c["became_enabled"] is True for c in step["candidates"])
        summary = {"revision": revision, "run_id": run_id, "engine": browser.version, "seed": seed,
                   "family": "local-publisher-catalog-v1", "partition": "development_only",
                   "verified_deliveries": 0, "tasks": len(attempts), **counts}
    (folder / "report.json").write_text(json.dumps({**summary, "attempts": attempts}, indent=2), encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_FACTORY_DIR / "publisher")
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--revision")
    args = parser.parse_args()
    revision = args.revision or (args.root / "latest").read_text(encoding="ascii").strip()
    print(json.dumps(run(args.root, args.seed, revision), indent=2))


if __name__ == "__main__":
    main()

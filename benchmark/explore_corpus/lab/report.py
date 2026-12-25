"""Post-action oracle for the closed fixture graph. Never imported by the policy."""
from __future__ import annotations

from collections import Counter
import json

from .fixture import _build
from .history import _minimize
from .summary import render
from .tasks import cases, verify


def annotate(attempt, reference, graph, files):
    """Enumerate every reachable terminal. No validity inference from observed clicks."""
    node = "static" if attempt["layout"] == "static" else "start"

    def viable(option):
        if "href" in option:
            return verify(reference, "download", [files[option["href"]]])["correct"]
        return any(viable(child) for child in graph[option["next"]]["controls"])

    labels = []
    for step in attempt["steps"]:
        state = graph[node]
        controls = state["controls"]
        if step["stage"] != state["step"] or len(controls) != len(step["candidates"]):
            raise ValueError("graph/observation mismatch")
        for i, (opt, observed) in enumerate(zip(controls, step["candidates"], strict=True)):
            expected = _minimize({"text": opt["label"]}, i)
            if any(expected[k] != observed[k] for k in ("ordinal", "arch", "platform", "version", "format", "mirror")):
                raise ValueError("observation order differs from fixture")
            if not observed["visible"] or observed["disabled"]:
                raise ValueError("ineligible control in fixture graph")
        chosen = step["chosen_index"]
        if reference["decision"] == "download":
            valid = [i for i, opt in enumerate(controls) if viable(opt)]
            label = {"valid_indices": valid, "selected_valid": chosen in valid,
                     "state": "answerable" if valid else "unreachable_after_earlier_choice"}
        else:
            # The endpoint tests the response. No claim about intermediate actions.
            label = {"valid_indices": None, "selected_valid": None, "state": "terminal_only"}
        labels.append(label)
        if step["action"] == "click":
            node = controls[chosen]["next"]
    return labels


def _metrics(rows):
    return {
        "attempts": len(rows), "correct": sum(r["correct"] for r in rows),
        "outcomes": dict(Counter(r["reason"] for r in rows)),
    }


def publish(folder, metadata, attempts, structured):
    refs = {goal["id"]: (goal, ref) for goal, ref in cases()}
    graphs = {}
    pairs = {}
    stages = Counter()
    wins = Counter()
    totals = Counter()
    with (folder / "decisions.jsonl").open("x", encoding="utf-8") as data:
        for attempt in attempts:
            seed, task = attempt["seed"], attempt["task_id"]
            if seed not in graphs:
                graphs[seed] = _build(seed)
            goal, reference = refs[task]
            labels = annotate(attempt, reference, *graphs[seed])
            pairs.setdefault((seed, task, attempt["layout"]), {})[attempt["policy"]] = attempt
            first_loss = True
            prefix = []
            for step, label in zip(attempt["steps"], labels, strict=True):
                totals["decisions"] += 1
                totals["candidates"] += len(step["candidates"])
                if label["state"] == "answerable":
                    totals["answerable_decisions"] += 1
                    if not label["selected_valid"] and first_loss:
                        stages[attempt["policy"] + "/" + step["stage"]] += 1
                        first_loss = False
                row = {
                    "lineage": {"attempt_id": attempt["attempt_id"], "seq": step["seq"],
                                "seed": seed, "policy": attempt["policy"], "family": "sampleapp-v1"},
                    "inputs": {"goal": {k: v for k, v in goal.items() if k != "id"},
                               "stage": step["stage"], "history": prefix, "options": step["candidates"]},
                    "targets": label,
                    "observed": {"action": step["action"], "index": step["chosen_index"],
                                 "result": step["result"]},
                }
                data.write(json.dumps(row, allow_nan=False) + "\n")
                if step["action"] == "click":
                    chosen = step["candidates"][step["chosen_index"]]
                    prefix.append({k: chosen[k] for k in ("version", "platform", "arch", "format")})
    for pair in pairs.values():
        blind, goal = pair["blind"], pair["goal"]
        wins[("both_correct" if blind["correct"] else "both_failed") if blind["correct"] == goal["correct"]
             else ("goal_wins" if goal["correct"] else "blind_wins")] += 1
    summary = {
        "engine_version": metadata["browser_version"], "unique_goals": len(refs),
        "browser": {f"{layout}/{policy}": _metrics(
            [a for a in attempts if a["layout"] == layout and a["policy"] == policy])
            for layout in ("static", "dynamic") for policy in ("blind", "goal")},
        "structured": _metrics(structured), "paired": dict(wins),
        "first_invalid_selection": dict(stages), **totals,
    }
    result = {"metadata": metadata, "summary": summary, "structured": structured,
              "attempts": [{k: v for k, v in a.items() if k != "steps"} for a in attempts]}
    (folder / "report.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    (folder / "summary.md").write_text(render(metadata, summary, attempts), encoding="utf-8")
    return summary

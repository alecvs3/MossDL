"""Compare live Explore reports on identical inputs, keeping gates in the denominator.

python -m benchmark.explore_corpus.compare_runs reports/old.json reports/new.json
Use train for prioritization, val for regression checks. Never tune on holdout.
"""
from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlsplit


def _index(report: dict) -> dict:
    rows = report["outcomes"]
    index = {row["id"]: row for row in rows}
    if not rows or len(index) != len(rows):
        raise ValueError("Expected a non-empty report with unique site IDs")
    if any(row["split"] not in {"train", "val"} for row in rows):
        raise ValueError("Only train and val may be used for iterative comparisons")
    return index


def _route(row: dict) -> bool:
    return row["status"] in {"pass_direct", "pass_plugin", "pass_multipart"}


def _review_reason(row: dict) -> str:
    # Historic reports include scripts served as attachments and unrelated
    # documentation. Flag suspect routes without silently rewriting history.
    if not _route(row):
        return ""
    path = urlsplit(row.get("resolved_url") or "").path.lower()
    if path.endswith((".js", ".css", ".svg", ".adoc")) or "/documentation/" in path:
        return "page resource or documentation"
    if "bf:direct_file" in row.get("hop_trace", []):
        return "browser capture"
    if row["status"] == "pass_plugin" and not row.get("tier_used", "").startswith("plugin:"):
        return "check provider handoff"
    return ""


def _problem(row: dict) -> str:
    if row.get("detail") == "creator_shop_requires_selection":
        return "manual shop selection"
    if "preview:retry_source" in row.get("hop_trace", []):
        return "preview selected"
    for step in row.get("hop_trace", []):
        if step.startswith("bf_err:gave up after"):
            return "browser timeout"
        if step.startswith("bf_err:no download button"):
            return "no eligible control"
        if step.startswith(("bf_err:no file after", "bf_err:loop detected")):
            return "follow stalled"
    if any("_err:" in step for step in row.get("hop_trace", [])):
        return "hop exception"
    if row["status"] == "bucket_b_plugin_gap":
        return "provider gap on " + row["terminal_host"]
    if row["status"] == "bucket_a_ranking":
        return "candidate lower in list"
    if row["status"] == "bucket_c_mechanics":
        return "follow stalled" if row.get("total_elements") else "empty page"
    return row["status"]


def compare(*reports: dict) -> dict:
    if len(reports) < 2:
        raise ValueError("Supply at least two reports in chronological order")
    runs = [_index(r) for r in reports]
    first, last = runs[0], runs[-1]
    keys = ("split", "url", "expected_outcome", "expected_terminal_host")
    for run in runs[1:]:
        if run.keys() != first.keys() or any(
            first[i].get(k) != run[i].get(k) for i in first for k in keys
        ):
            raise ValueError("Corpus changed. Re-run the baseline with identical sites and expectations.")

    result = {}
    for split in ("train", "val"):
        ids = sorted(i for i in first if first[i]["split"] == split)
        if not ids:
            continue
        groups = defaultdict(list)
        for i in ids:
            if split == "train" and not _route(last[i]) and last[i]["status"] not in {
                "bucket_d_gate", "dead_upstream", "runner_error"
            }:
                groups[_problem(last[i])].append(i)
        priorities = []
        for reason, members in groups.items():
            repeated = [i for i in members if all(not _route(r[i]) for r in runs)]
            priorities.append(dict(reason=reason, sites=members, persistent_misses=repeated))
        priorities.sort(key=lambda p: (-len(p["persistent_misses"]), -len(p["sites"]), p["reason"]))
        result[split] = {
            "total": len(ids),
            "routes_by_run": [sum(_route(r[i]) for i in ids) for r in runs],
            "latest_status": dict(Counter(last[i]["status"] for i in ids)),
            "gains": [i for i in ids if not _route(first[i]) and _route(last[i])],
            "losses": [i for i in ids if _route(first[i]) and not _route(last[i])],
            "changed_destinations": [i for i in ids if _route(first[i]) and _route(last[i])
                                     and first[i].get("terminal_host") != last[i].get("terminal_host")],
            "new_gates": [i for i in ids if first[i]["status"] != "bucket_d_gate"
                          and last[i]["status"] == "bucket_d_gate"],
            "review_queue": priorities,
            "audit_routes": {i: reason for i in ids if (reason := _review_reason(last[i]))},
            "suspect_baseline_losses": {i: reason for i in ids if not _route(last[i])
                                        and (reason := _review_reason(first[i]))},
        }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", type=Path, nargs="+")
    paths = parser.parse_args().reports
    print(json.dumps(compare(*(json.loads(p.read_text(encoding="utf-8")) for p in paths)), indent=2))

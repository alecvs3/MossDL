"""Revisit reported CAPTCHA stops without replaying saved URLs or exporting sessions."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from benchmark.explore_corpus.live_runner import run_live_suite


def audit(report: dict) -> list[dict]:
    rows = report["outcomes"]
    if any(row["split"] not in {"train", "val"} for row in rows):
        raise ValueError("Use a train/validation report only")
    targets = {row["id"]: row for row in rows if row.get("gate_type") == "captcha_gate"}
    if not targets:
        return []
    live = run_live_suite(splits=sorted({x["split"] for x in targets.values()}),
                          site_ids=set(targets), record_snapshots=False, max_workers=1)
    results = []
    for row in live["outcomes"]:
        results.append({
            "id": row["id"], "domain": row["domain"],
            "prior_stage": "follower" if "bf:captcha" in targets[row["id"]].get("hop_trace", []) else "other",
            "status": row["status"], "gate_type": row["gate_type"],
            "gate_host": row["gate_host"], "gate_evidence": row["gate_evidence"],
            "step_limit": any(h.startswith("bf_err:no file after ") for h in row["hop_trace"]),
        })
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    output = json.dumps(audit(json.loads(args.report.read_text(encoding="utf-8"))), indent=2)
    if args.out:
        args.out.write_text(output + "\n", encoding="utf-8")
    print(output)

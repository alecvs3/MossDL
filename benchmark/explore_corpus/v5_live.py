"""Single-attempt live teacher bridge. One directory per attempt, one ledger per site."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
import time
from pathlib import Path

from .v5_agent_harness import step_click_clearcote
from .v5_dataset import CaptureShard, build_labels, build_candidate
from .v5_hop_recorder import redact_url
from .v5_signals import SignalRecorder
from .v5_teacher import alternatives


def write(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")
    tmp.replace(path)


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def decide(folder, step, goal, url, raw, text):
    rows = []
    for c in raw:
        if c["visible"] and not c["disabled"]:
            n = build_candidate(c, hop_index=step)
            rows.append([c["index"], c["base_score"], round(c["goal_v1"][0], 3),
                         n["text"][:110], n["href_host"], n["href_path_shape"][:140]])
    rows.sort(key=lambda x: (-x[1], -x[2], x[0]))
    view = dict(goal=goal, page=redact_url(url)[0], rows=rows,
                text=re.sub(r"https?://\S+", "[link]", text)[:4000])
    write(folder / f"{step}.view", view)
    path = folder / f"{step}.pick"
    deadline = time.monotonic() + 1800
    while not path.exists():
        if time.monotonic() >= deadline:
            return dict(index=None, reason="Teacher unavailable", role="unresolved")
        time.sleep(0.2)
    choice = read(path)
    if not choice.get("reason") or not choice.get("role"):
        raise ValueError("Record a role and rationale for each choice")
    idx = choice["index"]
    if idx is not None:
        if type(idx) is not int or idx not in {x[0] for x in rows}:
            raise ValueError("Selection outside the rendered enabled controls")
        choice["competitors"] = [z["index"] for z in alternatives(raw, idx)[:6]]
    return choice


def decide_tab(folder, step, urls):
    """Ask which unexpected tab to follow. None closes them all and stays on the page."""
    write(folder / f"{step}t.view", dict(tabs=[redact_url(u)[0] for u in urls]))
    path = folder / f"{step}t.pick"
    deadline = time.monotonic() + 600
    while not path.exists():
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.2)
    pick = read(path)["tab"]
    if pick is not None and not 0 <= pick < len(urls):
        raise ValueError("Tab choice outside the opened tabs")
    return pick


def annotate(record, choices):
    annotations = []
    for hop, choice in zip(record["hops"], choices, strict=True):
        # A proposed route is provisional. An alternative needs independent outcome review.
        selected = hop["chosen_index"]
        positive = [selected] if selected is not None and choice["role"] == "route" else []
        unknown = [z["index"] for z in hop["candidates"] if z["index"] not in positive]
        hop["labels"] = build_labels(valid_indices=positive, unknown_indices=unknown,
                                     candidate_ranks={i: 1 for i in positive})
        annotations.append(dict(hop=hop["hop_index"], candidates_digest=hop["candidates_digest"],
                                chosen=selected, outcome=hop["outcome"], **choice))
    return annotations


async def run(args):
    root = args.root
    plan = read(root / "manifest.json")["targets"][args.domain]
    goal = plan["goal"]
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", args.attempt):
        raise ValueError("Use a unique attempt slug")
    url = args.url or plan["url"]
    ledger = root / (args.domain + "_sites.json")
    folder = root / "work" / args.attempt
    folder.mkdir(parents=True, exist_ok=False)
    notes, choices = {}, []

    def observe(i, page_url, text):
        notes[i] = text

    def choose(step, page_url, raw):
        choice = decide(folder, step, goal, page_url, raw, notes.pop(step))
        choices.append(choice)
        return choice["index"]

    record = await step_click_clearcote(
        url, [], goal=goal, choose=choose, observe_page=observe, site_id=args.domain,
        source=root.name, annotator=args.worker, follow_popup=True, max_steps=args.steps,
        signals=SignalRecorder(folder) if args.signals else None,
        choose_tab=(lambda i, urls: decide_tab(folder, i, urls)) if args.signals else None,
        settle_ms=args.settle, extra_selector=args.extra, ready_selector=args.ready)
    annotations = annotate(record, choices)
    shard = root / (args.attempt + ".jsonl")
    with CaptureShard(shard) as out:
        out.append(record)
    branch = dict(route=record["start_url_redacted"], evidence=shard.name, record_id=record["record_id"],
                  shard_sha256=hashlib.sha256(shard.read_bytes()).hexdigest(), annotations=annotations,
                  disposition=record["disposition_v1"], outcome=record["terminal"]["status"],
                  extra_selector=args.extra, ready_selector=args.ready)
    write(folder / "branch.json", branch)
    # Separate processes can finish different branches of one site concurrently.
    lock = folder.parent / (args.domain + ".lock")
    for _ in range(100):
        try:
            lock.mkdir()
            break
        except FileExistsError:
            time.sleep(0.1)
    else:
        raise TimeoutError(f"Ledger locked. Recover checkpoint from {folder}")
    try:
        data = read(ledger) if ledger.exists() else {args.domain: dict(goal=goal, branches=[])}
        site = data[args.domain]
        if site["goal"] != goal:
            raise ValueError("Goal changed since first attempt")
        site["branches"].append(branch)
        site["next_step"] = branch["disposition"]
        write(ledger, data)
    finally:
        lock.rmdir()
    print(args.attempt, branch["disposition"], branch["outcome"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("worker")
    parser.add_argument("domain")
    parser.add_argument("attempt")
    parser.add_argument("--url")
    parser.add_argument("--settle", type=int, default=2600)
    parser.add_argument("--steps", type=int, default=10)
    parser.add_argument("--extra", default="")
    parser.add_argument("--ready", default="")
    parser.add_argument("--signals", action="store_true", help="save screenshots, looks, tabs and file checks beside the shard")
    asyncio.run(run(parser.parse_args()))

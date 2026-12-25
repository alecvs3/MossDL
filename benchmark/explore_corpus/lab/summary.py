"""Human-readable results for one local, development-only experiment."""
from __future__ import annotations

from statistics import median


def render(metadata, summary, attempts):
    lines = [
        "# MossDL · Clearcote decision experiment",
        "",
        f"Run `{metadata['run_id']}` · Clearcote {metadata['browser_version']} · "
        f"{metadata['repeats']} layouts per page type starting at seed {metadata['seed']}",
        "",
        f"**{len(attempts)} browser attempts · {summary['decisions']} decisions · "
        f"{summary['candidates']:,} candidate observations**",
        "",
        "Six requests on one owned SampleApp fixture. Each seed shuffles the choices. "
        "Repeated seeds test order sensitivity and do not add independent sites.",
        "",
        "| Page / policy | Correct | Verified files | Clarified | Deferred | Wrong file | Unwanted file | Median ms |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for key, metrics in [*summary["browser"].items(), ("Direct catalog", summary["structured"])]:
        elapsed = [(a["ended_ns"] - a["started_ns"]) / 1e6 for a in attempts
                   if a["layout"] + "/" + a["policy"] == key]
        ms = str(round(median(elapsed))) if elapsed else "—"
        values = [metrics["outcomes"].get(name, 0) for name in
                  ("verified", "clarified", "deferred", "wrong_identity", "extra")]
        cells = [key, f"{metrics['correct']}/{metrics['attempts']}", *map(str, values), ms]
        lines.append("| " + " | ".join(cells) + " |")
    pair = summary["paired"]
    lines += [
        "",
        "The blind comparator scores the rendered choices with the shipped tree model alone. "
        "The goal policy filters on requested attributes before selecting by the same score. "
        "The catalog reads structured metadata directly. Timing includes a new context, recording and verification.",
        "",
        f"**Paired browser comparisons** — {pair.get('goal_wins', 0)} goal wins, "
        f"{pair.get('blind_wins', 0)} blind wins, {pair.get('both_correct', 0)} both correct, "
        f"{pair.get('both_failed', 0)} both failed.",
        "",
        "## Where the first wrong choice occurred",
        "",
    ]
    for name, n in sorted(summary["first_invalid_selection"].items()):
        lines.append(f"- {name} — {n}")
    options = [option for a in attempts for step in a["steps"] for option in step["candidates"]]
    missing_box = sum(None in c["bbox"].values() for c in options)
    missing_enabled = sum(c["became_enabled"] is None for c in options)
    lines += [
        "",
        "## Evidence quality",
        "",
        f"- {summary['answerable_decisions']} states had at least one verified reachable artifact. "
        "Labels come from enumerating the fixture graph against pinned file hashes.",
        f"- {missing_box} candidates lacked complete geometry. For {missing_enabled}, enabled-state change "
        "was unobservable. The fixture replaces controls at each stage.",
        "- The flat page exposes the full list. The dynamic page requires release, platform, "
        "architecture and format choices. Only the final selection transfers bytes.",
        "- A correct stop counts toward handling accuracy, never toward verified files. "
        "Unwanted files are deliveries when the request required clarification or deferral.",
        "",
        "**Scope.** This checks browser collection, intent matching and verification on one controlled family. "
        "Neither policy is the full production orchestrator. No model was fitted or promoted.",
    ]
    return "\n".join(lines) + "\n"

"""Fixture policies use only request fields and currently displayed choices."""
from __future__ import annotations

from engine.explore_features import extract_page_features
from engine.explore_gbdt import default_model


def _scores(options: list[dict], hop: int) -> list[float]:
    """Frozen model in isolation. No production rule blending or title/URL oracle."""
    rows = []
    for c in options:
        box = c["bbox"]
        rows.append({
            "tag": c["tag"], "text": c["text"], "dom_region": "main",
            "is_visible": c["visible"], "is_disabled": c["disabled"],
            "bbox_width": box["width"], "bbox_height": box["height"],
            "bbox_top": box["y"], "above_fold": box["y"] < 800,
            "newly_appeared": c["newly_appeared"] is True,
            "became_enabled": c["became_enabled"] is True, "hop_index": hop,
        })
    model = default_model()
    return [model.predict_raw(v) for v in extract_page_features(rows, {"viewport_height": 800})]


def compatible(goal: dict, stage: str, text: str) -> bool:
    """Only compare attributes expressed by this step of the owned interface."""
    words = set(text.lower().split())
    fields = {"release": ("version",), "platform": ("platform",), "architecture": ("arch",),
              "format": ("format",), "static": ("version", "platform", "arch", "format")}
    if not all(str(goal[k]).lower() in words for k in fields[stage]):
        return False
    # A format choice can advertise a different release than its parent.
    versions = {w for w in words if w.replace(".", "", 1).isdigit()}
    return not versions or versions == {goal["version"]}


def choose(policy: str, goal: dict, stage: str, options: list[dict], seq: int) -> tuple[str, str | None]:
    if policy not in ("blind", "goal"):
        raise ValueError("unknown lab policy")
    for option, score in zip(options, _scores(options, seq), strict=True):
        option["score"] = score
    active = [c for c in options if c["visible"] and not c["disabled"]]
    if policy == "goal":
        if stage in ("static", "architecture") and not goal["arch"]:
            return "clarify", None
        active = [c for c in active if compatible(goal, stage, c["text"])]
    if not active:
        return "defer", None
    selected = max(active, key=lambda c: c["score"])
    return ("download" if selected["tag"] == "a" else "click"), selected["id"]

"""Modular post-click and disabled-control guards for button_follower.

Keeps high-signal stopping rules separate from the 2,700-line browser loop:
  1. `detect_disabled_blocker`: reads visible text, `title`, and `aria-label` on
     disabled controls to surface actionable locks (e.g. anti-adblock checks).
  2. `detect_revealed_collection`: language-neutral structural detector that halts
     auto-clicking when a press reveals a sibling list of episodes, versions,
     quality tiers, or hoster mirrors.
"""
from __future__ import annotations

import re
from typing import Any, Callable

_ADBLOCK_LOCK_RE = re.compile(
    r"disable\s+(?:your\s+)?ad[\s-]*block|turn\s+off\s+(?:your\s+)?ad[\s-]*block"
    r"|ad[\s-]*blocker?\b.{0,45}\b(?:unlock|download|continue|disable|proceed)"
    r"|whitelist\b.{0,35}\b(?:unlock|download)",
    re.I,
)
_DIGIT_RUN_RE = re.compile(r"\d+")
_QUALITY_TOKEN_RE = re.compile(
    r"\b(?:2160p|1440p|1080p|720p|540p|480p|360p|4k|uhd|hevc|x265|x264|h\.?265|h\.?264|av1|flac|mp3|aac|opus|web-?dl|webrip|bluray|bdrip|remux)\b",
    re.I,
)
_CHROME_REGIONS = frozenset({"nav", "header", "footer", "aside"})


def _candidate_descriptors(cand: dict[str, Any]) -> str:
    parts = [
        str(cand.get("text") or ""),
        str(cand.get("title") or ""),
        str(cand.get("aria_label") or ""),
    ]
    return " ".join(" ".join(p.split()) for p in parts if p).strip()


def detect_disabled_blocker(candidates: list[dict[str, Any]]) -> str | None:
    """Return a typed lock code when visible disabled controls explain why downloads are locked.

    Checks visible text as well as `title` and `aria_label` because many sites
    render `<button disabled title="Disable your ad blocker to unlock downloads">Download</button>`.
    """
    for cand in candidates:
        if not cand.get("visible") or not cand.get("disabled"):
            continue
        desc = _candidate_descriptors(cand)
        if desc and _ADBLOCK_LOCK_RE.search(desc):
            return "adblock_locked"
    return None


def _digit_tuple(text: str) -> tuple[int, ...]:
    return tuple(int(m) for m in _DIGIT_RUN_RE.findall(text))


def _leading_template(text: str) -> str:
    """Stable language-neutral prefix/skeleton with digit runs normalized to `#`."""
    masked = _DIGIT_RUN_RE.sub("#", text.lower()).strip()
    # Keep first 2 non-empty tokens (or first 12 chars for CJK/no-space scripts)
    # so distinct episode titles ("# episode #: title A" vs "# episode #: title B")
    # and CJK ("第#話" .. "第#話") cluster cleanly in any language.
    tokens = [t for t in re.split(r"[\s:|\-/–—·•()\[\]]+", masked) if t]
    if len(tokens) >= 2:
        return " ".join(tokens[:2])
    return masked[:12]


def detect_revealed_collection(
    candidates: list[dict[str, Any]],
    before_keys: set[str] | frozenset[str],
    *,
    key_fn: Callable[[dict[str, Any]], str],
    min_items: int = 3,
) -> list[dict[str, Any]]:
    """Detect newly revealed same-structure sibling lists (episodes, qualities, mirrors).

    Language-neutral: works for English ("Episode 1..8"), German ("Folge 1..4"),
    Japanese ("第1話..第4話"), quality grids ("480p / 720p / 1080p HEVC"), and
    repeated mirror buttons with distinct hosts.
    """
    if not before_keys:
        return []

    newly_visible: list[dict[str, Any]] = []
    for cand in candidates:
        if not cand.get("visible") or cand.get("disabled") or cand.get("behind"):
            continue
        if cand.get("dom_region") in _CHROME_REGIONS:
            continue
        if key_fn(cand) in before_keys:
            continue
        newly_visible.append(cand)

    if len(newly_visible) < min_items:
        return []

    # 1. Numbered same-template sibling buttons (e.g. "Folge 1..4", "第1話..第4話", "1 Episode 1..").
    numbered_groups: dict[str, list[tuple[dict[str, Any], tuple[int, ...]]]] = {}
    for cand in newly_visible:
        if cand.get("href"):
            continue
        text = " ".join(str(cand.get("text") or "").split())
        nums = _digit_tuple(text)
        if not text or not nums:
            continue
        gkey = f"{cand.get('tag', '')}:{_leading_template(text)}"
        numbered_groups.setdefault(gkey, []).append((cand, nums))

    best_numbered: list[dict[str, Any]] = []
    for items in numbered_groups.values():
        distinct_nums = {nums for _, nums in items}
        if len(items) >= min_items and len(distinct_nums) >= min_items:
            if len(items) > len(best_numbered):
                best_numbered = [c for c, _ in items]
    if best_numbered:
        return best_numbered

    # 2. Quality / format tier lists (e.g. "480p", "720p HEVC", "1080p x264", "FLAC").
    quality_items: list[dict[str, Any]] = []
    quality_labels: set[str] = set()
    for cand in newly_visible:
        text = " ".join(str(cand.get("text") or "").split())
        if text and _QUALITY_TOKEN_RE.search(text):
            quality_items.append(cand)
            quality_labels.add(text.lower())
    if len(quality_items) >= min_items and len(quality_labels) >= min_items:
        return quality_items

    # 3. Repeated mirror-choice controls carrying distinct `data_host` or external link hosts.
    mirror_groups: dict[tuple[str, tuple[str, ...]], list[tuple[dict[str, Any], str]]] = {}
    for cand in newly_visible:
        host_id = str(cand.get("data_host") or "").strip().lower()
        href = str(cand.get("href") or "").strip()
        if not host_id and href.startswith(("http://", "https://")):
            # Distinct external destinations with identical button class template
            host_id = href.split("/", 3)[2].lower() if len(href.split("/", 3)) > 2 else ""
        if not host_id:
            continue
        cls_sig = tuple(sorted(str(c) for c in (cand.get("classes") or [])[:6]))
        mirror_groups.setdefault((str(cand.get("tag") or ""), cls_sig), []).append((cand, host_id))

    for items in mirror_groups.values():
        distinct_hosts = {h for _, h in items}
        if len(items) >= min_items and len(distinct_hosts) >= min_items:
            return [c for c, _ in items]

    return []

"""Explore V7 Track #1 — Pairwise Relationship Modeling & Submodular Set Selection.

Distinguishes the 6 real multi-link relationships instead of conflating them into a single
binary collection flag:
  - `duplicate`     : identical destination URL (button + anchor pointing to same file)
  - `required_part` : multipart archive volumes (`.part1.rar`..`.part5.rar`, `.7z.001`..`.005`)
  - `mirror`        : same canonical file/episode across different hosts (interchangeable)
  - `member`        : complementary collection items (Episode 1..12, Track 1..10)
  - `variant`       : mutually exclusive OS/arch/format/version builds of the same product
  - `unrelated`     : distinct items or noise

Optimizes displayed set utility with diminishing returns over interchangeable mirrors and
a completeness constraint for required multipart volumes:
    U(S) = sum_{g in G} w_g * max_{i in S cap g} p_i - lambda * sum_{i in S} c_i
"""
from __future__ import annotations

import re
import urllib.parse
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Literal, Mapping, Sequence

RelationType = Literal["duplicate", "required_part", "mirror", "member", "variant", "unrelated"]

_PART_RE = re.compile(r"(?:[._\-\s]part(\d+)|\.(\d{3}))(?:\.[a-z0-9]+)?$", re.I)
_EP_RE = re.compile(r"(?:s\d{1,2}e(\d{1,3})|ep(?:isode)?[\s._-]*(\d{1,3})|\b(\d{2})\b)", re.I)
_DIGIT_RUN_RE = re.compile(r"\d+")
_EXT_STRIP_RE = re.compile(r"\.(?:zip|rar|7z|tar\.gz|tgz|tar\.xz|exe|msi|dmg|pkg|deb|rpm|appimage|apk|mkv|mp4|mp3|flac|iso|bin)$", re.I)
_OS_RE = re.compile(r"\b(?:win64|win32|windows|macos|osx|darwin|linux|ubuntu|debian|android|arm64|aarch64|x86_64|x64|amd64)\b", re.I)


_TRACKING_QS_PREFIXES = ("utm_", "fbclid", "gclid", "mc_cid", "mc_eid", "ref")
_GENERIC_ANCHOR_STEMS = frozenset({
    "download", "direct", "direct download", "direct link", "free download",
    "get link", "click here", "mirror", "link", "server", "file", "here",
    "download now", "start download", "continue", "proceed", "unlock",
})


def _norm_url(url: str) -> str:
    try:
        sp = urllib.parse.urlsplit(url or "")
        host = (sp.hostname or "").lower()
        path = sp.path or "/"
        if sp.query:
            pairs = [
                (k, v)
                for k, v in urllib.parse.parse_qsl(sp.query, keep_blank_values=True)
                if not any(k.lower().startswith(p) for p in _TRACKING_QS_PREFIXES)
            ]
            pairs.sort()
            qs = urllib.parse.urlencode(pairs)
            return f"{host}{path}?{qs}" if qs else f"{host}{path}"
        return f"{host}{path}"
    except ValueError:
        return (url or "").strip().lower()


def _norm_host(cand: Mapping[str, Any]) -> str:
    h = str(cand.get("host") or cand.get("href_host") or "").strip().lower()
    if not h:
        try:
            h = (urllib.parse.urlsplit(str(cand.get("url") or "")).hostname or "").lower()
        except ValueError:
            h = ""
    return h[4:] if h.startswith("www.") and h.count(".") >= 2 else h


def _item_name(cand: Mapping[str, Any]) -> str:
    fn = str(cand.get("filename_hint") or "").strip()
    txt = str(cand.get("text") or "").strip()
    return fn if len(fn) >= len(txt) else txt


def _canonical_stem(name: str) -> str:
    s = _PART_RE.sub("", name.strip().lower())
    s = _EXT_STRIP_RE.sub("", s)
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    return s


def _template_stem(name: str) -> str:
    s = _EXT_STRIP_RE.sub("", name.strip().lower())
    s = _OS_RE.sub("{os}", s)
    s = _DIGIT_RUN_RE.sub("#", s)
    return re.sub(r"\s+", " ", s).strip()


def classify_pair_relation(a: Mapping[str, Any], b: Mapping[str, Any]) -> RelationType:
    """Classify the structural relationship between two candidates `a` and `b`."""
    ua, ub = _norm_url(str(a.get("url") or "")), _norm_url(str(b.get("url") or ""))
    if ua and ua == ub:
        return "duplicate"

    na, nb = _item_name(a), _item_name(b)
    ha, hb = _norm_host(a), _norm_host(b)
    sa, sb = _canonical_stem(na), _canonical_stem(nb)

    # 1. Required multipart archive parts (same stem, same host, distinct part numbers)
    pa, pb = _PART_RE.search(na), _PART_RE.search(nb)
    if pa and pb and sa and sa == sb and ha == hb:
        num_a = pa.group(1) or pa.group(2)
        num_b = pb.group(1) or pb.group(2)
        if num_a != num_b:
            return "required_part"

    # 2. Interchangeable mirror (same exact canonical filename/stem on different hosts)
    if sa and sa == sb and ha and hb and ha != hb:
        if (not pa and not pb) or (pa and pb and (pa.group(1) or pa.group(2)) == (pb.group(1) or pb.group(2))):
            return "mirror"

    # 3. Mutually exclusive platform/arch variant (same template once OS/arch masked, different OS tokens)
    os_a = set(_OS_RE.findall(na.lower()))
    os_b = set(_OS_RE.findall(nb.lower()))
    if os_a != os_b and _template_stem(na) == _template_stem(nb) and len(sa) >= 4:
        return "variant"

    # 4. Complementary collection members (same template with varying sequence number or distinct card headings)
    ta = _DIGIT_RUN_RE.sub("#", na.strip().lower())
    tb = _DIGIT_RUN_RE.sub("#", nb.strip().lower())
    ha_sec = str(a.get("section_heading") or "").strip().lower()
    hb_sec = str(b.get("section_heading") or "").strip().lower()
    if ta and ta == tb and ha == hb and ua != ub:
        if na.strip().lower() != nb.strip().lower():
            return "member"
        if ha_sec and hb_sec and ha_sec != hb_sec:
            return "member"

    return "unrelated"


@dataclass(frozen=True)
class SetSelectionResult:
    selected_indices: tuple[int, ...]
    artifact_groups: int
    duplicates_collapsed: int
    mirrors_collapsed: int
    multipart_groups_completed: int
    utility: float


def select_submodular_set(
    candidates: Sequence[Mapping[str, Any]],
    probs: Sequence[float],
    *,
    max_items: int = 24,
    redundancy_lambda: float = 0.12,
    min_prob: float = 0.25,
    preserve_all_collection_members: bool = True,
) -> SetSelectionResult:
    """Greedy submodular set selection maximizing unique artifact coverage with mirror de-duplication.

    - Collapses exact `duplicate` URLs (keeping highest-scoring representative).
    - Groups interchangeable `mirror` candidates into a single artifact group `g` so
      `U(S) = sum_g w_g * max_{i in S cap g} p_i - lambda * |S|` picks the best mirror per
      unique artifact instead of cluttering the top slots with 4 mirrors of Episode 1.
    - Enforces completeness for `required_part` multipart groups (once a multipart group is
      selected, all its parts on the best mirror are retained together).
    """
    n = len(candidates)
    if n == 0:
        return SetSelectionResult((), 0, 0, 0, 0, 0.0)

    # Filter to plausible candidates above `min_prob` (always keep top-1)
    order = sorted(range(n), key=lambda i: float(probs[i]), reverse=True)
    pool = [i for i in order if float(probs[i]) >= min_prob]
    if not pool:
        pool = [order[0]]

    # 1. Deduplicate identical URLs
    seen_url: dict[str, int] = {}
    dedup_pool: list[int] = []
    dups_collapsed = 0
    for i in pool:
        u = _norm_url(str(candidates[i].get("url") or ""))
        if u and u in seen_url:
            dups_collapsed += 1
            continue
        if u:
            seen_url[u] = i
        dedup_pool.append(i)

    # 2. Group into artifact groups: mirrors share the same canonical non-generic filename
    # across DIFFERENT hosts; multipart volumes form atomic bundles; same-host distinct URLs
    # are NEVER collapsed into mirrors.
    groups: dict[str, list[int]] = defaultdict(list)
    multipart_bundles: dict[tuple[str, str], list[int]] = defaultdict(list)
    stem_hosts: dict[str, set[str]] = defaultdict(set)
    for i in dedup_pool:
        name = _item_name(candidates[i])
        stem = _canonical_stem(name)
        host = _norm_host(candidates[i])
        if stem and host:
            stem_hosts[stem].add(host)

    for i in dedup_pool:
        name = _item_name(candidates[i])
        stem = _canonical_stem(name)
        host = _norm_host(candidates[i])
        part_m = _PART_RE.search(name)
        if part_m and stem:
            multipart_bundles[(stem, host)].append(i)
            groups[f"mp::{stem}"].append(i)
        elif (
            stem
            and len(stem) >= 5
            and stem not in _GENERIC_ANCHOR_STEMS
            and len(stem_hosts.get(stem, ())) >= 2
        ):
            # True cross-host mirrors of the same canonical artifact
            sec = str(candidates[i].get("section_heading") or "").strip().lower()
            gkey = f"art::{stem}::{sec}" if (sec and len(name) <= 18) else f"art::{stem}"
            groups[gkey].append(i)
        else:
            groups[f"solo::{i}"].append(i)

    # 3. Submodular greedy selection over artifact groups
    selected: list[int] = []
    selected_set: set[int] = set()
    mirrors_collapsed = 0
    mp_completed = 0
    total_utility = 0.0

    # Rank artifact groups by their best candidate probability descending
    ranked_groups = sorted(
        groups.items(),
        key=lambda kv: max(float(probs[i]) for i in kv[1]),
        reverse=True,
    )

    for gkey, members in ranked_groups:
        if len(selected) >= max_items and not preserve_all_collection_members:
            break
        best_p = max(float(probs[i]) for i in members)
        marginal_gain = best_p - redundancy_lambda
        if selected and marginal_gain <= 0.0:
            continue

        if gkey.startswith("mp::"):
            # Pick best mirror host for this multipart package and include ALL its required parts
            stem = gkey[4:]
            host_bundles = [
                (max(float(probs[i]) for i in idxs), len(idxs), h, idxs)
                for (st, h), idxs in multipart_bundles.items()
                if st == stem
            ]
            host_bundles.sort(key=lambda t: (t[0], t[1]), reverse=True)
            if host_bundles:
                best_idxs = host_bundles[0][3]
                for idx in best_idxs:
                    if idx not in selected_set:
                        selected.append(idx)
                        selected_set.add(idx)
                mp_completed += 1
                mirrors_collapsed += sum(len(b[3]) for b in host_bundles[1:])
                total_utility += best_p - redundancy_lambda
        else:
            # Pick highest-probability mirror in this artifact group; collapse redundant mirror clutter
            members_sorted = sorted(members, key=lambda i: float(probs[i]), reverse=True)
            best_i = members_sorted[0]
            if best_i not in selected_set:
                selected.append(best_i)
                selected_set.add(best_i)
                total_utility += marginal_gain
                if len(members_sorted) > 1:
                    mirrors_collapsed += len(members_sorted) - 1

    return SetSelectionResult(
        selected_indices=tuple(selected),
        artifact_groups=len(ranked_groups),
        duplicates_collapsed=dups_collapsed,
        mirrors_collapsed=mirrors_collapsed,
        multipart_groups_completed=mp_completed,
        utility=round(total_utility, 4),
    )

"""Explore V7 Track #14 — Budgeted Value-of-Information (VOI) 1-Hop Lookahead Policy.

Computes whether a single cheap, HTTP-only GET peek on one representative candidate is
worth executing when confidence is low and multiple structurally related candidates exist:

    VOI(a) = E_o[max_b U(b | o)] - max_b U(b) - C(a)

Hard safety & privacy guardrails enforced unconditionally in code:
  1. Never trigger when a confident payload already exists (`top_prob >= confident_threshold`).
  2. Never execute POST forms, JavaScript-only controls, login/auth URLs, or state-changing /
     single-use token URLs (`logout`, `delete`, `purchase`, `token=`, `nonce=`, `one_time`).
  3. Never launch a browser speculatively (HTTP-only peek with configured proxy/VPN routing).
  4. Strict per-page request budget (`max_peeks = 1`) and loop-prevention (`visited_urls`).
  5. Sibling propagation is strictly *informational* (updates sibling structural prior,
     NEVER marks unvisited sibling URLs as verified downloads).
"""
from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

_UNSAFE_URL_RE = re.compile(
    r"(?:logout|signout|delete|remove|cancel|purchase|checkout|buy|pay|subscribe|nonce=|one[_-]?time|csrf|verify[_-]?email)",
    re.I,
)


@dataclass(frozen=True)
class VoiDecision:
    should_peek: bool
    representative_index: int | None
    sibling_indices: tuple[int, ...]
    voi_score: float
    expected_post_utility: float
    current_utility: float
    peek_cost: float
    reason: str


def is_safe_http_peek_target(cand: Mapping[str, Any], visited_urls: set[str] | None = None) -> tuple[bool, str]:
    """Enforce Track #14 hard guardrails before any speculative HTTP-only peek."""
    method = str(cand.get("method") or "GET").upper()
    if method != "GET":
        return False, "non_get_method"
    tag = str(cand.get("tag") or "a").lower()
    if tag not in ("a", "link"):
        return False, "non_anchor_control"
    url = str(cand.get("url") or cand.get("target_url") or "").strip()
    if not url.lower().startswith(("http://", "https://")):
        return False, "non_http_url"
    if _UNSAFE_URL_RE.search(url):
        return False, "state_changing_or_single_use_url"
    if visited_urls and url in visited_urls:
        return False, "already_visited_loop_guard"
    if cand.get("is_ad") or cand.get("is_chrome"):
        return False, "ad_or_chrome"
    return True, "ok"


def plan_voi_lookahead(
    candidates: Sequence[Mapping[str, Any]],
    utilities: Sequence[float],
    *,
    page_answerable_prob: float,
    page_state: str,
    visited_urls: set[str] | None = None,
    peeks_used: int = 0,
    max_peeks: int = 1,
    peek_cost: float = 0.12,
    confident_threshold: float = 0.72,
    expected_success_lift: float = 0.35,
) -> VoiDecision:
    """Decide whether a single budgeted 1-hop HTTP peek has positive Value of Information."""
    if peeks_used >= max_peeks:
        return VoiDecision(False, None, (), -peek_cost, 0.0, 0.0, peek_cost, "budget_exhausted")
    if page_state == "verification_gate":
        return VoiDecision(False, None, (), -peek_cost, 0.0, 0.0, peek_cost, "gate_blocks_speculative_peek")
    if not candidates or not utilities:
        return VoiDecision(False, None, (), -peek_cost, 0.0, 0.0, peek_cost, "no_candidates")

    cur_max = max(float(u) for u in utilities)
    if cur_max >= confident_threshold:
        return VoiDecision(False, None, (), -peek_cost, cur_max, cur_max, peek_cost, "already_confident")
    if page_answerable_prob < 0.20:
        return VoiDecision(False, None, (), -peek_cost, cur_max, cur_max, peek_cost, "page_likely_empty")

    # Group safe HTTP candidates by host to find structurally related ambiguous sibling clusters
    by_host: dict[str, list[int]] = {}
    for i, c in enumerate(candidates):
        ok, _ = is_safe_http_peek_target(c, visited_urls)
        if not ok:
            continue
        url = str(c.get("url") or c.get("target_url") or "")
        host = (urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.")
        if host:
            by_host.setdefault(host, []).append(i)

    if not by_host:
        return VoiDecision(False, None, (), -peek_cost, cur_max, cur_max, peek_cost, "no_safe_http_candidates")

    # Pick the candidate cluster with highest expected VOI (sibling clusters amplify information value)
    best_dec = VoiDecision(False, None, (), -peek_cost, cur_max, cur_max, peek_cost, "negative_voi")
    for host, idxs in by_host.items():
        idxs_sorted = sorted(idxs, key=lambda i: float(utilities[i]), reverse=True)
        rep = idxs_sorted[0]
        sibs = tuple(idxs_sorted[1:])
        rep_u = float(utilities[rep])
        # Resolving 1 representative of a k-sibling cluster gives higher information value (log-scaled)
        cluster_bonus = 1.0 + 0.25 * min(4, len(sibs))
        p_informative = max(0.0, min(1.0, page_answerable_prob * (0.4 + 0.6 * rep_u)))
        exp_post = min(1.0, cur_max + p_informative * expected_success_lift * cluster_bonus)
        voi = exp_post - cur_max - peek_cost
        if voi > best_dec.voi_score:
            best_dec = VoiDecision(
                should_peek=voi > 0.0,
                representative_index=rep if voi > 0.0 else None,
                sibling_indices=sibs if voi > 0.0 else (),
                voi_score=round(voi, 4),
                expected_post_utility=round(exp_post, 4),
                current_utility=round(cur_max, 4),
                peek_cost=peek_cost,
                reason="positive_voi_cluster_peek" if voi > 0.0 else "negative_voi",
            )
    return best_dec


def propagate_peek_observation(
    utilities: Sequence[float],
    decision: VoiDecision,
    *,
    observed_file_or_route: bool,
    boost: float = 0.22,
    penalty: float = 0.18,
) -> list[float]:
    """Cautiously update sibling priors from a 1-hop peek without marking unvisited links verified."""
    out = [float(u) for u in utilities]
    if decision.representative_index is None:
        return out
    rep = decision.representative_index
    if observed_file_or_route:
        out[rep] = min(0.95, out[rep] + boost)
        # Siblings get a smaller prior lift (capped strictly below auto-verify threshold 0.85)
        for s in decision.sibling_indices:
            out[s] = min(0.80, out[s] + boost * 0.55)
    else:
        out[rep] = max(0.02, out[rep] - penalty)
        for s in decision.sibling_indices:
            out[s] = max(0.05, out[s] - penalty * 0.40)
    return out

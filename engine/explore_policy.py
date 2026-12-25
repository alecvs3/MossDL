"""Explore V7 Unified Decision Policy (Tracks #10 & #12).

Separates three distinct product decisions instead of collapsing them into a single
70-point threshold:
  1. Visibility     : Whether the user can see and inspect an option (user-initiated crawls
                      always surface their best candidates/clusters even at low confidence).
  2. Recommendation : Whether Explore stars/highlights an item (`P_answerable >= 0.60` and
                      factored confidence >= 0.70).
  3. Automation     : Whether Explore may act/follow unprompted (`P_answerable >= 0.80`,
                      factored confidence >= 0.85, clean state, zero gate/auth/ad flags).

Confidence is factored strictly as:
    P(Y_i = 1 | X) = P(A = 1 | X) * P(Y_i = 1 | A = 1, X)
so empty, gate, or waiting pages abstain honestly instead of fabricating a 90% winner.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Sequence

PageState = Literal[
    "direct_downloads",
    "intermediate_nav",
    "collection",
    "verification_gate",
    "no_useful_candidate",
]

DecisionTier = Literal["recommended", "possible", "low"]

# Explicit policy thresholds (empirically auditable; independent of ranking model weights)
RECOMMEND_PAGE_MIN = 0.60
RECOMMEND_CAND_MIN = 0.70
AUTOMATE_PAGE_MIN = 0.80
AUTOMATE_CAND_MIN = 0.85
POSSIBLE_CAND_MIN = 0.25


@dataclass(frozen=True)
class CandidateDecision:
    index: int
    conditional_prob: float
    factored_prob: float
    tier: DecisionTier
    visible: bool
    recommended: bool
    auto_follow_allowed: bool
    reason: str


@dataclass(frozen=True)
class PagePolicyDecision:
    page_state: PageState
    page_answerable_prob: float
    abstain: bool
    banner_mode: Literal["confident", "possible", "gate", "empty"]
    candidates: tuple[CandidateDecision, ...]


def evaluate_page_policy(
    conditional_probs: Sequence[float],
    *,
    page_answerable_prob: float,
    page_state: PageState,
    is_chrome: Sequence[bool] | None = None,
    is_ad_or_auth: Sequence[bool] | None = None,
    is_followable_or_file: Sequence[bool] | None = None,
    min_visible_fallback: int = 5,
) -> PagePolicyDecision:
    """Apply V7 explicit Visibility / Recommendation / Automation separation to a scored page."""
    n = len(conditional_probs)
    p_ans = max(0.0, min(1.0, float(page_answerable_prob)))
    chrome = is_chrome if is_chrome is not None else (False,) * n
    blocked = is_ad_or_auth if is_ad_or_auth is not None else (False,) * n
    actionable = is_followable_or_file if is_followable_or_file is not None else (True,) * n

    factored = [
        0.0 if (chrome[i] or blocked[i]) else max(0.0, min(1.0, p_ans * max(0.0, min(1.0, float(conditional_probs[i])))))
        for i in range(n)
    ]

    is_gate = page_state == "verification_gate"
    abstain = is_gate or page_state == "no_useful_candidate" or p_ans < RECOMMEND_PAGE_MIN
    allow_auto_page = (not is_gate) and page_state in ("direct_downloads", "intermediate_nav") and p_ans >= AUTOMATE_PAGE_MIN

    order = sorted(range(n), key=lambda i: factored[i], reverse=True)
    top_idx = order[0] if order else -1

    # Visibility invariant (Track #12): never bury every non-chrome actionable candidate on a crawl
    fallback_visible: set[int] = set()
    for i in order:
        if not chrome[i] and not blocked[i] and actionable[i]:
            fallback_visible.add(i)
            if len(fallback_visible) >= min_visible_fallback:
                break

    decisions: list[CandidateDecision] = []
    any_rec = False
    any_possible = False

    for i in range(n):
        fp = factored[i]
        cp = max(0.0, min(1.0, float(conditional_probs[i])))
        if chrome[i] or blocked[i]:
            decisions.append(CandidateDecision(
                index=i, conditional_prob=cp, factored_prob=0.0,
                tier="low", visible=False, recommended=False, auto_follow_allowed=False,
                reason="chrome_or_blocked",
            ))
            continue

        rec = (not abstain) and fp >= RECOMMEND_CAND_MIN
        auto_ok = (
            allow_auto_page
            and i == top_idx
            and fp >= AUTOMATE_CAND_MIN
            and actionable[i]
        )
        if rec:
            tier: DecisionTier = "recommended"
            visible = True
            any_rec = True
            reason = "confident_match"
        elif fp >= POSSIBLE_CAND_MIN or i in fallback_visible:
            tier = "possible"
            visible = True
            any_possible = True
            reason = "possible_route" if not abstain else "low_confidence_visible_fallback"
        else:
            tier = "low"
            visible = False
            reason = "below_threshold"

        decisions.append(CandidateDecision(
            index=i,
            conditional_prob=cp,
            factored_prob=fp,
            tier=tier,
            visible=visible,
            recommended=rec,
            auto_follow_allowed=auto_ok,
            reason=reason,
        ))

    if is_gate:
        banner_mode: Literal["confident", "possible", "gate", "empty"] = "gate"
    elif any_rec:
        banner_mode = "confident"
    elif any_possible:
        banner_mode = "possible"
    else:
        banner_mode = "empty"

    return PagePolicyDecision(
        page_state=page_state,
        page_answerable_prob=p_ans,
        abstain=abstain,
        banner_mode=banner_mode,
        candidates=tuple(decisions),
    )


def apply_multiroute_runtime_policy(
    raw_scores: Sequence[float],
    *,
    is_self_url: Sequence[float],
    visited_mask: Sequence[bool] | None = None,
    boilerplate_bhat: Sequence[float] | None = None,
    domain_pages_seen: int = 0,
    self_loop_penalty: float = 2.5,
    visited_loop_penalty: float = 3.0,
    boilerplate_weight: float = 1.25,
) -> list[float]:
    """Apply runtime anti-loop and calibrated multi-page boilerplate penalties.

    - Strictly penalizes exact self-loop URLs and previously visited trajectory URLs so
      multi-hop navigation never clicks back onto the current page or oscillates A <-> B.
    - Applies Track #13 `B_hat` boilerplate penalty ONLY when `domain_pages_seen >= 2`
      so single-page cold starts experience zero train/test density shift.
    """
    n = len(raw_scores)
    vis = visited_mask if visited_mask is not None else (False,) * n
    bhat = boilerplate_bhat if (boilerplate_bhat is not None and domain_pages_seen >= 2) else None
    out: list[float] = []
    for i in range(n):
        s = float(raw_scores[i])
        if i < len(is_self_url) and float(is_self_url[i]) > 0.5:
            s -= self_loop_penalty
        if i < len(vis) and bool(vis[i]):
            s -= visited_loop_penalty
        if bhat is not None and i < len(bhat):
            s -= boilerplate_weight * max(0.0, float(bhat[i]))
        out.append(s)
    return out


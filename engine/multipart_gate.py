"""The two multi-part package holds, as pure decisions over the parts' states.

``engine/service.py`` applies the side effects (state transitions, waiting,
telemetry); these functions only decide. Rust ``transfer-core`` implements the
same rules (``orchestrator_package_gate``), and ``engine/host_control.py`` picks
which answer is used (migration step 6).

1. **Sibling release.** Later parts wait as ``pending_probe`` ("Waiting for
   Part 1") until part 1 is proven or any part is streaming; then they are
   released one per stagger interval, with at most three resolving at once.
   When part 1 is missing, failed, canceled or paused, the lowest usable part
   leads instead (``pick_leader``). After two failed parts the rest wait for the
   user, because each new leader can cost a CAPTCHA.
2. **Payload hold** (DataNodes). A resolved part waits until every live sibling
   owns a direct link, unless a sibling is already streaming; bounded by a timeout.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

STREAMING_STATES = frozenset({"downloading", "verifying", "postprocessing", "completed"})
RESOLVING_STATES = frozenset({"resolving", "preflight", "needs_user"})
ACTIVE_LANE_STATES = RESOLVING_STATES | frozenset({"queued", "retrying"})
PLAN_READY_STATES = frozenset({"preflight"}) | STREAMING_STATES
ABANDONED_STATES = frozenset({"failed", "canceled", "paused"})
# Siblings in these states never block the payload hold: waiting on them held
# every worker slot and deadlocked the package for 120 s.
DEFERRED_STATES = frozenset({"pending_probe", "queued", "needs_user", "retrying"})
MAX_RESOLVE_LANES = 3
MAX_FAILED_LEADERS = 2
# A held part takes the lead only after the package has been unchanged this long,
# so parts still being added or paused one by one do not start a wrong leader.
LEADER_SETTLE_SECONDS = 3.0


@dataclass(frozen=True)
class Member:
    id: str
    part: int
    state: str


@dataclass
class SiblingDecision:
    part1_released: bool
    hold: list[str] = field(default_factory=list)  # queued siblings to park as pending_probe
    release: str | None = None  # the one pending_probe sibling to queue now
    active_lanes: int = 0
    max_lanes: int = 0

    def as_dict(self) -> dict[str, object]:
        return {"part1_released": self.part1_released, "hold": sorted(self.hold), "release": self.release,
                "active_lanes": self.active_lanes, "max_lanes": self.max_lanes}


@dataclass
class PayloadDecision:
    release: bool
    reason: str  # "already_streaming" | "all_ready" | "timeout" | "waiting"
    pending: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {"release": self.release, "reason": self.reason, "pending": sorted(self.pending)}


def pick_leader(members: Iterable[Member]) -> Member | None:
    """The part the others wait for: the lowest one that can still make progress."""
    ordered = sorted(members, key=lambda m: m.part)
    return next((m for m in ordered if m.state not in ABANDONED_STATES), ordered[0] if ordered else None)


def out_of_leaders(members: Iterable[Member]) -> bool:
    """Too many parts failed for another one to start by itself."""
    states = [m.state for m in members]
    return states.count("failed") >= MAX_FAILED_LEADERS and not any(s in STREAMING_STATES for s in states)


def sibling_decision(members: Iterable[Member], part1_id: str, *, part1_proven: bool,
                     since_last_release: float, stagger: float,
                     leader_settled: bool = False,
                     max_lanes: int | None = None) -> SiblingDecision:
    """Which queued siblings to hold behind part 1, and which held sibling to release now."""
    members = list(members)
    part1 = next(m for m in members if m.id == part1_id)
    others = sorted((m for m in members if m.part > part1.part), key=lambda m: m.part)
    lane_cap = MAX_RESOLVE_LANES if max_lanes is None else max(1, min(MAX_RESOLVE_LANES, int(max_lanes)))
    effective_max_lanes = min(lane_cap, len(members))
    in_flight = sum(1 for m in members if m.state in RESOLVING_STATES)
    active = sum(1 for m in members if m.state in ACTIVE_LANE_STATES)
    # Once any part has streamed, the package stays unlocked even if part 1 later retries.
    released = any(m.state in STREAMING_STATES for m in members) or part1_proven
    decision = SiblingDecision(part1_released=released, active_lanes=active, max_lanes=effective_max_lanes)
    if not released:
        decision.hold = [m.id for m in others if m.state == "queued"]
        if part1.state == "pending_probe" and leader_settled and not in_flight and not out_of_leaders(members):
            decision.release = part1.id
    elif active < effective_max_lanes and since_last_release >= stagger:
        decision.release = next(
            (m.id for m in sorted(members, key=lambda m: m.part) if m.state == "pending_probe"), None)
    return decision


def payload_decision(task_id: str, members: Iterable[Member], *, timed_out: bool) -> PayloadDecision:
    """Whether this part may start its payload now."""
    members = list(members)
    if any(m.id != task_id and m.state in STREAMING_STATES for m in members):
        return PayloadDecision(True, "already_streaming")
    pending = [m.id for m in members
               if m.state not in ABANDONED_STATES and m.state not in PLAN_READY_STATES
               and m.state not in DEFERRED_STATES]
    if not pending:
        return PayloadDecision(True, "all_ready")
    if timed_out:
        return PayloadDecision(True, "timeout", pending)
    return PayloadDecision(False, "waiting", pending)

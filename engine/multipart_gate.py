"""The two multi-part package holds, as pure decisions over the parts' states.

``engine/service.py`` applies the side effects (state transitions, waiting,
telemetry); these functions only decide. Rust ``transfer-core`` implements the
same rules (``orchestrator_package_gate``), and ``engine/host_control.py`` picks
which answer is used (migration step 6).

1. **Sibling release.** Later parts wait as ``pending_probe`` ("Waiting for
   Part 1") until part 1 is proven or any part is streaming; then they are
   released one per stagger interval, with at most three resolving at once.
2. **Payload hold** (DataNodes). A resolved part waits until every live sibling
   owns a direct link, unless a sibling is already streaming; bounded by a timeout.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

STREAMING_STATES = frozenset({"downloading", "verifying", "postprocessing", "completed"})
RESOLVING_STATES = frozenset({"resolving", "preflight", "needs_user"})
PLAN_READY_STATES = frozenset({"preflight"}) | STREAMING_STATES
ABANDONED_STATES = frozenset({"failed", "canceled", "paused"})
# Siblings in these states never block the payload hold: waiting on them held
# every worker slot and deadlocked the package for 120 s.
DEFERRED_STATES = frozenset({"pending_probe", "queued", "needs_user", "retrying"})
MAX_RESOLVE_LANES = 3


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


def sibling_decision(members: Iterable[Member], part1_id: str, *, part1_proven: bool,
                     since_last_release: float, stagger: float) -> SiblingDecision:
    """Which queued siblings to hold behind part 1, and which held sibling to release now."""
    members = list(members)
    part1 = next(m for m in members if m.id == part1_id)
    others = sorted((m for m in members if m.part > part1.part), key=lambda m: m.part)
    max_lanes = min(MAX_RESOLVE_LANES, len(members))
    active = sum(1 for m in members if m.state in RESOLVING_STATES)
    # Once any part has streamed, the package stays unlocked even if part 1 later retries.
    released = any(m.state in STREAMING_STATES for m in members) or part1_proven
    decision = SiblingDecision(part1_released=released, active_lanes=active, max_lanes=max_lanes)
    if not released:
        decision.hold = [m.id for m in others if m.state == "queued"]
    elif active < max_lanes and since_last_release >= stagger:
        decision.release = next((m.id for m in others if m.state == "pending_probe"), None)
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

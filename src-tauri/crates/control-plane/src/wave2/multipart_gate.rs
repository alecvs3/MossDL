//! Exact Rust port of `engine/multipart_gate.py` (multi-part sibling release & payload holds).

use serde::{Deserialize, Serialize};

pub const MAX_RESOLVE_LANES: usize = 3;
pub const MAX_FAILED_LEADERS: usize = 2;
pub const LEADER_SETTLE_SECONDS: f64 = 3.0;

fn is_streaming(state: &str) -> bool {
    matches!(state, "downloading" | "verifying" | "postprocessing" | "completed")
}

fn is_resolving(state: &str) -> bool {
    matches!(state, "resolving" | "preflight" | "needs_user")
}

fn is_active_lane(state: &str) -> bool {
    is_resolving(state) || matches!(state, "queued" | "retrying")
}

fn is_plan_ready(state: &str) -> bool {
    state == "preflight" || is_streaming(state)
}

fn is_abandoned(state: &str) -> bool {
    matches!(state, "failed" | "canceled" | "paused")
}

fn is_deferred(state: &str) -> bool {
    matches!(state, "pending_probe" | "queued" | "needs_user" | "retrying")
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Member {
    pub id: String,
    pub part: i64,
    pub state: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Default, Serialize, Deserialize)]
pub struct SiblingDecision {
    pub part1_released: bool,
    pub hold: Vec<String>,
    pub release: Option<String>,
    pub active_lanes: usize,
    pub max_lanes: usize,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PayloadDecision {
    pub release: bool,
    pub reason: String,
    pub pending: Vec<String>,
}

/// The part the others wait for: the lowest part number that can still make progress.
pub fn pick_leader(members: &[Member]) -> Option<Member> {
    let mut ordered: Vec<&Member> = members.iter().collect();
    ordered.sort_by_key(|m| m.part);
    ordered
        .iter()
        .find(|m| !is_abandoned(&m.state))
        .or_else(|| ordered.first())
        .map(|m| (*m).clone())
}

/// True when too many parts failed for another one to start automatically.
pub fn out_of_leaders(members: &[Member]) -> bool {
    let failed_count = members.iter().filter(|m| m.state == "failed").count();
    failed_count >= MAX_FAILED_LEADERS && !members.iter().any(|m| is_streaming(&m.state))
}

/// Decide which queued siblings to hold behind part 1, and which held sibling to release now.
pub fn sibling_decision(
    members: &[Member],
    part1_id: &str,
    part1_proven: bool,
    since_last_release: f64,
    stagger: f64,
    leader_settled: bool,
    max_lanes: Option<i64>,
) -> SiblingDecision {
    let Some(part1) = members.iter().find(|m| m.id == part1_id) else {
        return SiblingDecision::default();
    };
    let mut others: Vec<&Member> = members.iter().filter(|m| m.part > part1.part).collect();
    others.sort_by_key(|m| m.part);

    let lane_cap = match max_lanes {
        None => MAX_RESOLVE_LANES,
        Some(v) => v.clamp(1, MAX_RESOLVE_LANES as i64) as usize,
    };
    let effective_max_lanes = lane_cap.min(members.len());
    let in_flight = members.iter().filter(|m| is_resolving(&m.state)).count();
    let active = members.iter().filter(|m| is_active_lane(&m.state)).count();
    let released = members.iter().any(|m| is_streaming(&m.state)) || part1_proven;

    let mut decision = SiblingDecision {
        part1_released: released,
        hold: Vec::new(),
        release: None,
        active_lanes: active,
        max_lanes: effective_max_lanes,
    };

    if !released {
        decision.hold = others
            .into_iter()
            .filter(|m| m.state == "queued")
            .map(|m| m.id.clone())
            .collect();
        if part1.state == "pending_probe"
            && leader_settled
            && in_flight == 0
            && !out_of_leaders(members)
        {
            decision.release = Some(part1.id.clone());
        }
    } else if active < effective_max_lanes && since_last_release >= stagger {
        let mut ordered: Vec<&Member> = members.iter().collect();
        ordered.sort_by_key(|m| m.part);
        decision.release = ordered
            .into_iter()
            .find(|m| m.state == "pending_probe")
            .map(|m| m.id.clone());
    }

    decision
}

/// Decide whether `task_id` may start its payload now.
pub fn payload_decision(task_id: &str, members: &[Member], timed_out: bool) -> PayloadDecision {
    if members
        .iter()
        .any(|m| m.id != task_id && is_streaming(&m.state))
    {
        return PayloadDecision {
            release: true,
            reason: "already_streaming".to_string(),
            pending: Vec::new(),
        };
    }
    let pending: Vec<String> = members
        .iter()
        .filter(|m| !is_abandoned(&m.state) && !is_plan_ready(&m.state) && !is_deferred(&m.state))
        .map(|m| m.id.clone())
        .collect();
    if pending.is_empty() {
        return PayloadDecision {
            release: true,
            reason: "all_ready".to_string(),
            pending,
        };
    }
    if timed_out {
        return PayloadDecision {
            release: true,
            reason: "timeout".to_string(),
            pending,
        };
    }
    PayloadDecision {
        release: false,
        reason: "waiting".to_string(),
        pending,
    }
}

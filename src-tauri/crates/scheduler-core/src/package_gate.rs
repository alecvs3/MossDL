//! Pure multi-part package holds (`siblings` and `payload` gates).
//!
//! Mirrors `engine/multipart_gate.py` rule for rule without any I/O or JSON dependency.

use serde::{Deserialize, Serialize};

const STREAMING: &[&str] = &["downloading", "verifying", "postprocessing", "completed"];
const RESOLVING: &[&str] = &["resolving", "preflight", "needs_user"];
const ACTIVE_LANES: &[&str] = &["resolving", "preflight", "needs_user", "queued", "retrying"];
const PLAN_READY: &[&str] = &["preflight", "downloading", "verifying", "postprocessing", "completed"];
const ABANDONED: &[&str] = &["failed", "canceled", "paused"];
const DEFERRED: &[&str] = &["pending_probe", "queued", "needs_user", "retrying"];
pub const MAX_RESOLVE_LANES: usize = 3;
/// Leaders that may fail before the rest wait for the user: each can cost a CAPTCHA.
pub const MAX_FAILED_LEADERS: usize = 2;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Member {
    pub id: String,
    #[serde(default)]
    pub part: u32,
    pub state: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SiblingsInput {
    pub members: Vec<Member>,
    pub part1_id: String,
    pub part1_proven: bool,
    pub since_last_release_s: f64,
    pub stagger_s: f64,
    pub leader_settled: bool,
    pub max_lanes: Option<usize>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SiblingsDecision {
    pub part1_released: bool,
    pub hold: Vec<String>,
    pub release: Option<String>,
    pub active_lanes: usize,
    pub max_lanes: usize,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PayloadInput {
    pub members: Vec<Member>,
    pub task_id: String,
    pub timed_out: bool,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PayloadDecision {
    pub release: bool,
    pub reason: String,
    pub pending: Vec<String>,
}

fn is(state: &str, set: &[&str]) -> bool {
    set.contains(&state)
}

pub fn decide_siblings(input: &SiblingsInput) -> Result<SiblingsDecision, String> {
    let part1 = input
        .members
        .iter()
        .find(|m| m.id == input.part1_id)
        .ok_or_else(|| format!("part1_id {:?} is not a member", input.part1_id))?;

    let mut others: Vec<&Member> = input
        .members
        .iter()
        .filter(|m| m.part > part1.part)
        .collect();
    others.sort_by_key(|m| m.part);
    let failed = input.members.iter().filter(|m| m.state == "failed").count();
    let lane_cap = input
        .max_lanes
        .map(|v| v.clamp(1, MAX_RESOLVE_LANES))
        .unwrap_or(MAX_RESOLVE_LANES);
    let max_lanes = lane_cap.min(input.members.len());
    let in_flight = input.members.iter().filter(|m| is(&m.state, RESOLVING)).count();
    let active = input.members.iter().filter(|m| is(&m.state, ACTIVE_LANES)).count();
    let released = input.part1_proven || input.members.iter().any(|m| is(&m.state, STREAMING));

    let mut hold: Vec<String> = Vec::new();
    let mut release: Option<String> = None;
    if !released {
        hold = others
            .iter()
            .filter(|m| m.state == "queued")
            .map(|m| m.id.clone())
            .collect();
        if part1.state == "pending_probe"
            && input.leader_settled
            && in_flight == 0
            && failed < MAX_FAILED_LEADERS
        {
            release = Some(part1.id.clone());
        }
    } else if active < max_lanes && input.since_last_release_s >= input.stagger_s {
        let mut waiting: Vec<&Member> = input
            .members
            .iter()
            .filter(|m| m.state == "pending_probe")
            .collect();
        waiting.sort_by_key(|m| m.part);
        release = waiting.first().map(|m| m.id.clone());
    }
    hold.sort();
    Ok(SiblingsDecision {
        part1_released: released,
        hold,
        release,
        active_lanes: active,
        max_lanes,
    })
}

pub fn decide_payload(input: &PayloadInput) -> PayloadDecision {
    if input
        .members
        .iter()
        .any(|m| m.id != input.task_id && is(&m.state, STREAMING))
    {
        return PayloadDecision {
            release: true,
            reason: "already_streaming".into(),
            pending: Vec::new(),
        };
    }
    let mut pending: Vec<String> = input
        .members
        .iter()
        .filter(|m| {
            !is(&m.state, ABANDONED) && !is(&m.state, PLAN_READY) && !is(&m.state, DEFERRED)
        })
        .map(|m| m.id.clone())
        .collect();
    pending.sort();
    let (release, reason) = if pending.is_empty() {
        (true, "all_ready")
    } else if input.timed_out {
        (true, "timeout")
    } else {
        (false, "waiting")
    };
    PayloadDecision {
        release,
        reason: reason.into(),
        pending,
    }
}

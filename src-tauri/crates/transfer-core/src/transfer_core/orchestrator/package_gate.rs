//! Multi-part package holds as pure decisions (`orchestrator_package_gate`).
//!
//! Mirrors `engine/multipart_gate.py` rule for rule; the engine runs either or
//! compares both (migration step 6).
//!
//! * `siblings`: later parts wait behind part 1 until it is proven or any part
//!   is streaming, then are released one per stagger interval, at most three
//!   resolving at once.
//!   A held part becomes the leader itself when no earlier part can lead
//!   (missing, failed, canceled or paused), unless two parts already failed.
//! * `payload` (DataNodes): a resolved part waits until every live sibling owns a
//!   direct link, unless one is already streaming; bounded by a timeout.

use serde::Deserialize;
use serde_json::{json, Value};

const STREAMING: &[&str] = &["downloading", "verifying", "postprocessing", "completed"];
const RESOLVING: &[&str] = &["resolving", "preflight", "needs_user"];
const ACTIVE_LANES: &[&str] = &["resolving", "preflight", "needs_user", "queued", "retrying"];
const PLAN_READY: &[&str] = &["preflight", "downloading", "verifying", "postprocessing", "completed"];
const ABANDONED: &[&str] = &["failed", "canceled", "paused"];
const DEFERRED: &[&str] = &["pending_probe", "queued", "needs_user", "retrying"];
const MAX_RESOLVE_LANES: usize = 3;
/// Leaders that may fail before the rest wait for the user: each can cost a CAPTCHA.
const MAX_FAILED_LEADERS: usize = 2;

#[derive(Debug, Clone, Deserialize)]
struct Member {
    id: String,
    #[serde(default)]
    part: u32,
    state: String,
}

fn is(state: &str, set: &[&str]) -> bool {
    set.contains(&state)
}

fn members(params: &Value) -> Result<Vec<Member>, String> {
    serde_json::from_value(params.get("members").cloned().unwrap_or_else(|| json!([])))
        .map_err(|e| format!("invalid package members: {e}"))
}

fn siblings(params: &Value) -> Result<Value, String> {
    let members = members(params)?;
    let part1_id = params.get("part1_id").and_then(Value::as_str).unwrap_or_default();
    let part1 = members
        .iter()
        .find(|m| m.id == part1_id)
        .ok_or_else(|| format!("part1_id {part1_id:?} is not a member"))?;
    let part1_proven = params.get("part1_proven").and_then(Value::as_bool).unwrap_or(false);
    let since_last = params.get("since_last_release_s").and_then(Value::as_f64).unwrap_or(f64::INFINITY);
    let stagger = params.get("stagger_s").and_then(Value::as_f64).unwrap_or(0.0);

    let mut others: Vec<&Member> = members.iter().filter(|m| m.part > part1.part).collect();
    others.sort_by_key(|m| m.part);
    let settled = params.get("leader_settled").and_then(Value::as_bool).unwrap_or(false);
    let failed = members.iter().filter(|m| m.state == "failed").count();
    let lane_cap = params
        .get("max_lanes")
        .and_then(Value::as_u64)
        .map(|v| (v as usize).clamp(1, MAX_RESOLVE_LANES))
        .unwrap_or(MAX_RESOLVE_LANES);
    let max_lanes = lane_cap.min(members.len());
    let in_flight = members.iter().filter(|m| is(&m.state, RESOLVING)).count();
    let active = members.iter().filter(|m| is(&m.state, ACTIVE_LANES)).count();
    let released = part1_proven || members.iter().any(|m| is(&m.state, STREAMING));

    let mut hold: Vec<String> = Vec::new();
    let mut release: Option<String> = None;
    if !released {
        hold = others.iter().filter(|m| m.state == "queued").map(|m| m.id.clone()).collect();
        if part1.state == "pending_probe" && settled && in_flight == 0 && failed < MAX_FAILED_LEADERS {
            release = Some(part1.id.clone());
        }
    } else if active < max_lanes && since_last >= stagger {
        let mut waiting: Vec<&Member> = members.iter().filter(|m| m.state == "pending_probe").collect();
        waiting.sort_by_key(|m| m.part);
        release = waiting.first().map(|m| m.id.clone());
    }
    hold.sort();
    Ok(json!({
        "part1_released": released,
        "hold": hold,
        "release": release,
        "active_lanes": active,
        "max_lanes": max_lanes,
    }))
}

fn payload(params: &Value) -> Result<Value, String> {
    let members = members(params)?;
    let task_id = params.get("task_id").and_then(Value::as_str).unwrap_or_default();
    let timed_out = params.get("timed_out").and_then(Value::as_bool).unwrap_or(false);
    if members.iter().any(|m| m.id != task_id && is(&m.state, STREAMING)) {
        return Ok(json!({ "release": true, "reason": "already_streaming", "pending": [] }));
    }
    let mut pending: Vec<String> = members
        .iter()
        .filter(|m| !is(&m.state, ABANDONED) && !is(&m.state, PLAN_READY) && !is(&m.state, DEFERRED))
        .map(|m| m.id.clone())
        .collect();
    pending.sort();
    let (release, reason) = if pending.is_empty() {
        (true, "all_ready")
    } else if timed_out {
        (true, "timeout")
    } else {
        (false, "waiting")
    };
    Ok(json!({ "release": release, "reason": reason, "pending": pending }))
}

pub(super) fn package_gate(params: &Value) -> Result<Value, String> {
    match params.get("action").and_then(Value::as_str).unwrap_or_default() {
        "siblings" => siblings(params),
        "payload" => payload(params),
        other => Err(format!("unknown package gate action: {other:?}")),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn m(id: &str, part: u32, state: &str) -> Value {
        json!({ "id": id, "part": part, "state": state })
    }

    #[test]
    fn siblings_wait_for_part1_then_release_one_per_stagger_within_three_lanes() {
        let held = package_gate(&json!({
            "action": "siblings", "part1_id": "p1", "part1_proven": false,
            "members": [m("p1", 1, "needs_user"), m("p2", 2, "queued"), m("p3", 3, "queued")],
        }))
        .unwrap();
        assert_eq!(held["part1_released"], false);
        assert_eq!(held["hold"], json!(["p2", "p3"]));

        let release = |since: f64, p1: &str| package_gate(&json!({
            "action": "siblings", "part1_id": "p1", "part1_proven": true,
            "since_last_release_s": since, "stagger_s": 2.0,
            "members": [m("p1", 1, p1), m("p2", 2, "pending_probe"), m("p3", 3, "pending_probe")],
        }))
        .unwrap();
        assert_eq!(release(5.0, "preflight")["release"], "p2", "lowest held part goes first");
        assert_eq!(release(1.0, "preflight")["release"], Value::Null, "inside the stagger");

        let full = package_gate(&json!({
            "action": "siblings", "part1_id": "p1", "part1_proven": true, "since_last_release_s": 9.0,
            "members": [m("p1", 1, "resolving"), m("p2", 2, "resolving"), m("p3", 3, "needs_user"), m("p4", 4, "pending_probe")],
        }))
        .unwrap();
        assert_eq!(full["release"], Value::Null, "three lanes busy");

        let streamed = package_gate(&json!({
            "action": "siblings", "part1_id": "p1", "part1_proven": false, "since_last_release_s": 9.0,
            "members": [m("p1", 1, "retrying"), m("p2", 2, "completed"), m("p3", 3, "pending_probe")],
        }))
        .unwrap();
        assert_eq!(streamed["part1_released"], true, "a streamed sibling unlocks the package for good");
        assert_eq!(streamed["release"], "p3");
    }

    #[test]
    fn payload_waits_only_for_siblings_actively_getting_a_link() {
        let gate = |members: Value, timed_out: bool| package_gate(&json!({
            "action": "payload", "task_id": "p1", "timed_out": timed_out, "members": members,
        }))
        .unwrap();
        let waiting = gate(json!([m("p1", 1, "preflight"), m("p2", 2, "resolving"), m("p3", 3, "needs_user")]), false);
        assert_eq!(waiting["release"], false);
        assert_eq!(waiting["pending"], json!(["p2"]), "needs_user is deferred, never waited on");
        assert_eq!(gate(json!([m("p1", 1, "preflight"), m("p2", 2, "resolving")]), true)["reason"], "timeout");
        assert_eq!(gate(json!([m("p1", 1, "preflight"), m("p2", 2, "downloading")]), false)["reason"], "already_streaming");
        assert_eq!(gate(json!([m("p1", 1, "preflight"), m("p2", 2, "failed"), m("p3", 3, "queued")]), false)["reason"], "all_ready");
        assert!(package_gate(&json!({ "action": "nope" })).is_err());
    }
}

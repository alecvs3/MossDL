//! JSON-RPC adapter for `orchestrator_package_gate`, delegating all pure rules
//! to `mossdl_scheduler_core::package_gate`.

use mossdl_scheduler_core::package_gate::{
    decide_payload, decide_siblings, Member, PayloadInput, SiblingsInput, MAX_RESOLVE_LANES,
};
use serde_json::{json, Value};

fn members(params: &Value) -> Result<Vec<Member>, String> {
    serde_json::from_value(params.get("members").cloned().unwrap_or_else(|| json!([])))
        .map_err(|e| format!("invalid package members: {e}"))
}

fn siblings(params: &Value) -> Result<Value, String> {
    let input = SiblingsInput {
        members: members(params)?,
        part1_id: params
            .get("part1_id")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string(),
        part1_proven: params
            .get("part1_proven")
            .and_then(Value::as_bool)
            .unwrap_or(false),
        since_last_release_s: params
            .get("since_last_release_s")
            .and_then(Value::as_f64)
            .unwrap_or(f64::INFINITY),
        stagger_s: params
            .get("stagger_s")
            .and_then(Value::as_f64)
            .unwrap_or(0.0),
        leader_settled: params
            .get("leader_settled")
            .and_then(Value::as_bool)
            .unwrap_or(false),
        max_lanes: params
            .get("max_lanes")
            .and_then(Value::as_u64)
            .map(|v| (v as usize).clamp(1, MAX_RESOLVE_LANES)),
    };
    let decision = decide_siblings(&input)?;
    Ok(json!({
        "part1_released": decision.part1_released,
        "hold": decision.hold,
        "release": decision.release,
        "active_lanes": decision.active_lanes,
        "max_lanes": decision.max_lanes,
    }))
}

fn payload(params: &Value) -> Result<Value, String> {
    let input = PayloadInput {
        members: members(params)?,
        task_id: params
            .get("task_id")
            .and_then(Value::as_str)
            .unwrap_or_default()
            .to_string(),
        timed_out: params
            .get("timed_out")
            .and_then(Value::as_bool)
            .unwrap_or(false),
    };
    let decision = decide_payload(&input);
    Ok(json!({
        "release": decision.release,
        "reason": decision.reason,
        "pending": decision.pending,
    }))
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

        let release = |since: f64, p1: &str| {
            package_gate(&json!({
                "action": "siblings", "part1_id": "p1", "part1_proven": true,
                "since_last_release_s": since, "stagger_s": 2.0,
                "members": [m("p1", 1, p1), m("p2", 2, "pending_probe"), m("p3", 3, "pending_probe")],
            }))
            .unwrap()
        };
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
        let gate = |members: Value, timed_out: bool| {
            package_gate(&json!({
                "action": "payload", "task_id": "p1", "timed_out": timed_out, "members": members,
            }))
            .unwrap()
        };
        let waiting = gate(
            json!([m("p1", 1, "preflight"), m("p2", 2, "resolving"), m("p3", 3, "needs_user")]),
            false,
        );
        assert_eq!(waiting["release"], false);
        assert_eq!(waiting["pending"], json!(["p2"]), "needs_user is deferred, never waited on");
        assert_eq!(gate(json!([m("p1", 1, "preflight"), m("p2", 2, "resolving")]), true)["reason"], "timeout");
        assert_eq!(gate(json!([m("p1", 1, "preflight"), m("p2", 2, "downloading")]), false)["reason"], "already_streaming");
        assert_eq!(gate(json!([m("p1", 1, "preflight"), m("p2", 2, "failed"), m("p3", 3, "queued")]), false)["reason"], "all_ready");
        assert!(package_gate(&json!({ "action": "nope" })).is_err());
    }
}

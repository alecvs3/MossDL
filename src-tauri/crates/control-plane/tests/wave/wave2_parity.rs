//! Cross-language differential parity tests for Wave 2 pure policy engines.
//! Verifies Rust (`mossdl_control_plane::wave2`) produces 100% identical outputs
//! to Python (`engine/`) on every case in `tests/cases/wave2_parity_cases.json`.

use mossdl_control_plane::wave2::{
    capture::{canonical_source, noise_reason, normalize_candidate, rank_candidates, redacted_url, source_fingerprint, RawCaptureCandidate},
    challenge_lifecycle::{advance, command_outcome, next_action, recover_after_restart, ChallengeLifecycle},
    challenge_routing::{route, ChallengeInput, RouteDecision, SolverCandidate},
    lifecycle::{archive_event_stage_map, is_legal_transition, solver_stage_map, stage_label, state_stage_sync},
    multipart_gate::{out_of_leaders, payload_decision, pick_leader, sibling_decision, Member},
    reliability::{classify_transport_signal, parse_retry_after, RetryPolicy},
};
use serde_json::Value;
use std::collections::BTreeMap;

const CASES_JSON: &str = include_str!("../cases/wave2_parity_cases.json");

fn doc() -> Value {
    serde_json::from_str(CASES_JSON).expect("valid wave2_parity_cases.json")
}

#[test]
fn wave2_lifecycle_parity() {
    let section = &doc()["lifecycle"];
    for c in section["stage_labels"].as_array().unwrap() {
        assert_eq!(stage_label(c["stage"].as_str()), c["expected"].as_str().unwrap());
    }
    for c in section["transitions"].as_array().unwrap() {
        let from = c["from"].as_str();
        let to = c["to"].as_str().unwrap();
        assert_eq!(is_legal_transition(from, to), c["expected"].as_bool().unwrap(), "transition {from:?} -> {to}");
    }
    for c in section["state_stage_sync"].as_array().unwrap() {
        assert_eq!(state_stage_sync(c["state"].as_str().unwrap()), c["expected"].as_str());
    }
    for c in section["solver_stage_map"].as_array().unwrap() {
        assert_eq!(solver_stage_map(c["step"].as_str().unwrap()), c["expected"].as_str());
    }
    for c in section["archive_event_stage_map"].as_array().unwrap() {
        assert_eq!(archive_event_stage_map(c["event"].as_str().unwrap()), c["expected"].as_str());
    }
}

#[test]
fn wave2_challenge_lifecycle_parity() {
    let section = &doc()["challenge_lifecycle"];
    for c in section["next_action"].as_array().unwrap() {
        assert_eq!(next_action(c["state"].as_str().unwrap()), c["expected"].as_str().unwrap());
    }
    for seq in section["sequences"].as_array().unwrap() {
        let name = seq["name"].as_str().unwrap();
        let mut lc = ChallengeLifecycle::new(1000.0);
        for (idx, step) in seq["steps"].as_array().unwrap().iter().enumerate() {
            let now = 1001.0 + idx as f64;
            let ok = match step["op"].as_str().unwrap() {
                "advance" => advance(&mut lc, step["to"].as_str().unwrap(), step["reason"].as_str().unwrap(), now),
                "recover" => recover_after_restart(&mut lc, now),
                other => panic!("unknown op {other}"),
            };
            assert_eq!(ok, step["ok"].as_bool().unwrap(), "{name}[{idx}] ok");
            assert_eq!(lc.state, step["state"].as_str().unwrap(), "{name}[{idx}] state");
            assert_eq!(lc.generation, step["generation"].as_u64().unwrap(), "{name}[{idx}] gen");
            assert_eq!(lc.history.len(), step["history_len"].as_u64().unwrap() as usize, "{name}[{idx}] hist");
        }
    }
    for c in section["command_outcomes"].as_array().unwrap() {
        let cmd_gen = c["cmd_gen"].as_u64();
        let outcome = if c["present"].as_bool().unwrap() {
            let lc = ChallengeLifecycle {
                state: c["state"].as_str().unwrap().to_string(),
                generation: c["current_gen"].as_u64().unwrap(),
                reason: String::new(),
                updated_at: 0.0,
                history: Vec::new(),
            };
            command_outcome(Some(&lc), cmd_gen)
        } else {
            command_outcome(None, cmd_gen)
        };
        assert_eq!(outcome, c["expected"].as_str(), "command_outcome: {c}");
    }
}

#[test]
fn wave2_challenge_routing_parity() {
    for case in doc()["challenge_routing"].as_array().unwrap() {
        let name = case["name"].as_str().unwrap();
        let challenge: ChallengeInput = serde_json::from_value(case["challenge"].clone()).unwrap();
        let solvers: Vec<SolverCandidate> = serde_json::from_value(case["solvers"].clone()).unwrap();
        let plan = route(
            &challenge,
            &solvers,
            case["automation_enabled"].as_bool().unwrap(),
            case["type_enabled"].as_bool().unwrap(),
        );
        let exp = &case["expected"];
        let automated: Vec<String> = serde_json::from_value(exp["automated"].clone()).unwrap();
        let shadow: Vec<String> = serde_json::from_value(exp["shadow"].clone()).unwrap();
        let manual: Vec<String> = serde_json::from_value(exp["manual"].clone()).unwrap();
        let decisions: Vec<RouteDecision> = serde_json::from_value(exp["decisions"].clone()).unwrap();
        assert_eq!(plan.automated, automated, "{name}: automated");
        assert_eq!(plan.shadow, shadow, "{name}: shadow");
        assert_eq!(plan.manual, manual, "{name}: manual");
        assert_eq!(plan.manual_required(), exp["manual_required"].as_bool().unwrap(), "{name}: manual_required");
        assert_eq!(plan.decisions, decisions, "{name}: decisions");
    }
}

#[test]
fn wave2_multipart_gate_parity() {
    let section = &doc()["multipart_gate"];
    for c in section["pick_leader"].as_array().unwrap() {
        let members: Vec<Member> = serde_json::from_value(c["members"].clone()).unwrap();
        let got = pick_leader(&members).map(|m| m.id);
        assert_eq!(got.as_deref(), c["expected"].as_str());
    }
    for c in section["out_of_leaders"].as_array().unwrap() {
        let members: Vec<Member> = serde_json::from_value(c["members"].clone()).unwrap();
        assert_eq!(out_of_leaders(&members), c["expected"].as_bool().unwrap());
    }
    for c in section["sibling_decision"].as_array().unwrap() {
        let name = c["name"].as_str().unwrap();
        let members: Vec<Member> = serde_json::from_value(c["members"].clone()).unwrap();
        let got = sibling_decision(
            &members,
            c["part1_id"].as_str().unwrap(),
            c["part1_proven"].as_bool().unwrap(),
            c["since_last_release"].as_f64().unwrap(),
            c["stagger"].as_f64().unwrap(),
            c["leader_settled"].as_bool().unwrap(),
            c["max_lanes"].as_i64(),
        );
        let exp = &c["expected"];
        let exp_hold: Vec<String> = serde_json::from_value(exp["hold"].clone()).unwrap();
        assert_eq!(got.part1_released, exp["part1_released"].as_bool().unwrap(), "{name}");
        assert_eq!(got.hold, exp_hold, "{name}: hold");
        assert_eq!(got.release.as_deref(), exp["release"].as_str(), "{name}: release");
        assert_eq!(got.active_lanes, exp["active_lanes"].as_u64().unwrap() as usize, "{name}: active_lanes");
        assert_eq!(got.max_lanes, exp["max_lanes"].as_u64().unwrap() as usize, "{name}: max_lanes");
    }
    for c in section["payload_decision"].as_array().unwrap() {
        let name = c["name"].as_str().unwrap();
        let members: Vec<Member> = serde_json::from_value(c["members"].clone()).unwrap();
        let got = payload_decision(c["task_id"].as_str().unwrap(), &members, c["timed_out"].as_bool().unwrap());
        let exp = &c["expected"];
        let exp_pending: Vec<String> = serde_json::from_value(exp["pending"].clone()).unwrap();
        assert_eq!(got.release, exp["release"].as_bool().unwrap(), "{name}");
        assert_eq!(got.reason, exp["reason"].as_str().unwrap(), "{name}");
        assert_eq!(got.pending, exp_pending, "{name}");
    }
}

#[test]
fn wave2_capture_parity() {
    let section = &doc()["capture"];
    for c in section["redacted_url"].as_array().unwrap() {
        let url = c["url"].as_str().unwrap();
        let exp = c["expected"].as_str().unwrap();
        assert_eq!(redacted_url(url), exp);
        assert_eq!(canonical_source(url), exp);
        assert_eq!(source_fingerprint(url), source_fingerprint(exp));
        assert_eq!(source_fingerprint(url).len(), 64);
    }
    for c in section["normalize_valid"].as_array().unwrap() {
        let raw: RawCaptureCandidate = serde_json::from_value(c["raw"].clone()).unwrap();
        let got = normalize_candidate(&raw, "browser").expect("valid candidate");
        let exp = &c["expected"];
        let exp_headers: BTreeMap<String, String> = serde_json::from_value(exp["headers"].clone()).unwrap();
        assert_eq!(got.url, exp["url"].as_str().unwrap());
        assert_eq!(got.method, exp["method"].as_str().unwrap());
        assert_eq!(got.headers, exp_headers);
        assert_eq!(got.referrer.as_deref(), exp["referrer"].as_str());
        assert_eq!(got.mime.as_deref(), exp["mime"].as_str());
        assert_eq!(got.filename.as_deref(), exp["filename"].as_str());
        assert!((got.confidence - exp["confidence"].as_f64().unwrap()).abs() < 1e-9);
        assert_eq!(got.page_url.as_deref(), exp["page_url"].as_str());
    }
    for c in section["normalize_invalid"].as_array().unwrap() {
        let raw: RawCaptureCandidate = serde_json::from_value(c.clone()).unwrap();
        assert!(normalize_candidate(&raw, "browser").is_err(), "expected error for {c}");
    }
    let rank = &section["rank_candidates"];
    let inputs: Vec<RawCaptureCandidate> = serde_json::from_value(rank["inputs"].clone()).unwrap();
    let ranked = rank_candidates(&inputs, rank["page_url"].as_str(), rank["limit"].as_u64().unwrap() as usize).unwrap();
    let exp_ranked = rank["expected"].as_array().unwrap();
    assert_eq!(ranked.len(), exp_ranked.len());
    for (got, exp) in ranked.iter().zip(exp_ranked.iter()) {
        assert_eq!(got.url, exp["url"].as_str().unwrap());
        assert_eq!(got.method, exp["method"].as_str().unwrap());
        assert!((got.confidence - exp["confidence"].as_f64().unwrap()).abs() < 1e-9);
    }
    for c in section["noise_reason"].as_array().unwrap() {
        assert_eq!(noise_reason(c["url"].as_str().unwrap()), c["expected"].as_str());
    }
}

#[test]
fn wave2_reliability_parity() {
    let section = &doc()["reliability"];
    for c in section["parse_retry_after"].as_array().unwrap() {
        let got = parse_retry_after(c["value"].as_str());
        let exp = c["expected"].as_f64();
        match (got, exp) {
            (None, None) => {}
            (Some(a), Some(b)) => assert!((a - b).abs() < 1e-9, "parse_retry_after {:?}: {a} vs {b}", c["value"]),
            _ => panic!("parse_retry_after mismatch for {:?}: got {got:?}, exp {exp:?}", c["value"]),
        }
    }
    for c in section["classify_transport_signal"].as_array().unwrap() {
        let status = c["status"].as_u64().map(|v| v as u16);
        let text = c["text"].as_str().unwrap();
        let headers: BTreeMap<String, String> = serde_json::from_value(c["headers"].clone()).unwrap();
        let sig = classify_transport_signal(status, text, &headers);
        let exp = &c["expected"];
        assert_eq!(sig.category, exp["category"].as_str().unwrap(), "{c}");
        assert_eq!(sig.retry_after_seconds, exp["retry_after_seconds"].as_f64(), "{c}");
        assert_eq!(sig.status_code, exp["status_code"].as_u64().map(|v| v as u16), "{c}");
        assert_eq!(sig.retryable(), exp["retryable"].as_bool().unwrap(), "{c}");
        assert_eq!(sig.failure_class().as_str(), exp["failure_class"].as_str().unwrap(), "{c}");
        assert_eq!(sig.evidence, exp["evidence"].as_str().unwrap(), "{c}");
    }
    for c in section["decide_retry"].as_array().unwrap() {
        let name = c["name"].as_str().unwrap();
        let policy: RetryPolicy = serde_json::from_value(c["policy"].clone()).unwrap();
        let got = policy.decide(
            c["error"].as_str().unwrap(),
            c["attempt"].as_u64().unwrap() as usize,
            c["status_code"].as_u64().map(|v| v as u16),
            c["retry_after"].as_f64(),
        );
        let exp = &c["expected"];
        assert_eq!(got.failure.as_str(), exp["failure"].as_str().unwrap(), "{name}: failure");
        assert_eq!(got.retry, exp["retry"].as_bool().unwrap(), "{name}: retry");
        assert_eq!(got.refresh_session, exp["refresh_session"].as_bool().unwrap(), "{name}: refresh_session");
        assert_eq!(got.switch_account, exp["switch_account"].as_bool().unwrap(), "{name}: switch_account");
        assert_eq!(got.switch_candidate, exp["switch_candidate"].as_bool().unwrap(), "{name}: switch_candidate");
        assert!((got.delay_seconds - exp["delay_seconds"].as_f64().unwrap()).abs() < 1e-9, "{name}: delay");
        assert_eq!(got.reason, exp["reason"].as_str().unwrap(), "{name}: reason");
    }
}

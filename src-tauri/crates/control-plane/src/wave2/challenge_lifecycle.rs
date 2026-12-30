//! Exact Rust port of `engine/challenge_lifecycle.py` (per-challenge state & generation machine).

use serde::{Deserialize, Serialize};

pub const DETECTED: &str = "detected";
pub const ROUTING: &str = "routing";
pub const SOLVING: &str = "solving";
pub const MANUAL: &str = "manual_required";
pub const VERIFYING: &str = "verifying";
pub const RESOLVED: &str = "resolved";
pub const REJECTED: &str = "rejected";
pub const PARKED: &str = "parked";
pub const EXPIRED: &str = "expired";
pub const SKIPPED: &str = "skipped";
pub const CANCELLED: &str = "cancelled";

pub const HISTORY_LIMIT: usize = 20;

pub fn is_terminal(state: &str) -> bool {
    matches!(state, RESOLVED | EXPIRED | SKIPPED | CANCELLED)
}

fn allowed_transitions(state: &str) -> &'static [&'static str] {
    match state {
        DETECTED => &[ROUTING, PARKED, MANUAL, VERIFYING, EXPIRED, SKIPPED, CANCELLED],
        PARKED => &[ROUTING, MANUAL, EXPIRED, SKIPPED, CANCELLED],
        ROUTING => &[SOLVING, MANUAL, EXPIRED, SKIPPED, CANCELLED],
        SOLVING => &[VERIFYING, MANUAL, EXPIRED, SKIPPED, CANCELLED],
        MANUAL => &[VERIFYING, ROUTING, EXPIRED, SKIPPED, CANCELLED],
        VERIFYING => &[RESOLVED, REJECTED, EXPIRED, CANCELLED],
        REJECTED => &[ROUTING, MANUAL, SKIPPED, CANCELLED],
        _ => &[],
    }
}

/// What the user can do in each challenge state (`"wait"`, `"answer"`, or `"none"`).
pub fn next_action(state: &str) -> &'static str {
    match state {
        DETECTED | PARKED | ROUTING | SOLVING | VERIFYING => "wait",
        MANUAL | REJECTED => "answer",
        _ => "none",
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ChallengeHistoryEntry {
    pub to: String,
    pub reason: String,
    pub at: f64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ChallengeLifecycle {
    pub state: String,
    pub generation: u64,
    pub reason: String,
    pub updated_at: f64,
    pub history: Vec<ChallengeHistoryEntry>,
}

impl ChallengeLifecycle {
    pub fn new(now: f64) -> Self {
        Self {
            state: DETECTED.to_string(),
            generation: 1,
            reason: DETECTED.to_string(),
            updated_at: now,
            history: Vec::new(),
        }
    }

    pub fn advance(&mut self, to: &str, reason: &str, now: f64) -> bool {
        advance(self, to, reason, now)
    }

    pub fn recover_after_restart(&mut self, now: f64) -> bool {
        recover_after_restart(self, now)
    }

    pub fn next_action(&self) -> &'static str {
        next_action(&self.state)
    }
}

/// Move `lifecycle` to `to` if legal. A fresh attempt after `rejected` bumps `generation`.
pub fn advance(lifecycle: &mut ChallengeLifecycle, to: &str, reason: &str, now: f64) -> bool {
    if lifecycle.state == to {
        return true;
    }
    if !allowed_transitions(&lifecycle.state).contains(&to) {
        return false;
    }
    if lifecycle.state == REJECTED && matches!(to, ROUTING | MANUAL) {
        lifecycle.generation += 1;
    }
    lifecycle.state = to.to_string();
    lifecycle.reason = reason.to_string();
    lifecycle.updated_at = now;
    if lifecycle.history.len() >= HISTORY_LIMIT {
        let drop_count = lifecycle.history.len() - (HISTORY_LIMIT - 1);
        lifecycle.history.drain(0..drop_count);
    }
    lifecycle.history.push(ChallengeHistoryEntry {
        to: to.to_string(),
        reason: reason.to_string(),
        at: now,
    });
    true
}

/// Why a UI command must not act (`None` when it may).
pub fn command_outcome(
    lifecycle: Option<&ChallengeLifecycle>,
    generation: Option<u64>,
) -> Option<&'static str> {
    let Some(record) = lifecycle else {
        return Some("unknown_challenge");
    };
    if let Some(expected_gen) = generation {
        if expected_gen != record.generation {
            return Some("stale");
        }
    }
    if is_terminal(&record.state) {
        return Some("closed");
    }
    if record.state == VERIFYING {
        return Some("duplicate");
    }
    None
}

/// Work in flight (`routing`, `solving`, `verifying`) when the engine restarted
/// cannot be trusted: hand it back to the user and bump `generation`.
pub fn recover_after_restart(lifecycle: &mut ChallengeLifecycle, now: f64) -> bool {
    if matches!(lifecycle.state.as_str(), ROUTING | SOLVING | VERIFYING) {
        lifecycle.state = MANUAL.to_string();
        lifecycle.reason = "engine restarted during the attempt; answer again".to_string();
        lifecycle.updated_at = now;
        lifecycle.generation += 1;
        return true;
    }
    false
}

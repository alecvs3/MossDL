//! Pure Startup & Dead-Stream Stall Watchdog (`ORCH-G6`).
//!
//! Rules (matching `engine/scheduler_pump.py:296-380`):
//! - Startup stall warning emitted when an active non-streaming task makes zero
//!   progress for `>= 15_000 ms` (re-emitted at most every `30_000 ms`).
//! - A streaming download whose sustained throughput stays below `0.5 MB/s`
//!   (`524_288 B/s`) past the grace period while `>= 1` sibling stream on the
//!   same host is transferring productively is restarted **at most once**
//!   (`restarts_so_far < 1`) with the **host concurrency ceiling strictly unchanged**.

use serde::{Deserialize, Serialize};
use std::collections::HashMap;

pub const STARTUP_STALL_WARN_MS: u64 = 15_000;
pub const STARTUP_STALL_REPEAT_MS: u64 = 30_000;
pub const DEAD_STREAM_SPEED_THRESHOLD_BPS: f64 = 512.0 * 1024.0; // 0.5 MiB/s
pub const DEAD_STREAM_GRACE_MS: u64 = 20_000;
pub const MAX_DEAD_STREAM_RESTARTS: u32 = 1;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WatchdogTaskSnapshot {
    pub task_id: String,
    pub host: String,
    pub state: String,
    pub completed_bytes: u64,
    pub speed_bps: f64,
    /// True when the task is legitimately waiting on a queue hold or hoster countdown timer.
    pub legitimately_waiting: bool,
    /// True when the task has received its first payload byte.
    pub has_started_streaming: bool,
    /// How many times this stream has already been restarted for stalling.
    pub stall_restart_count: u32,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub enum WatchdogAction {
    EmitStartupStallWarning {
        task_id: String,
        state: String,
        elapsed_ms: u64,
    },
    /// Restart a genuinely dead stream once. **Caller MUST NOT shrink the host ceiling.**
    RestartDeadStreamOnce {
        task_id: String,
        host: String,
        productive_siblings: usize,
        preserve_host_ceiling: bool,
    },
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
struct TrackedState {
    state: String,
    entered_at_ms: u64,
    last_warn_at_ms: Option<u64>,
    low_speed_since_ms: Option<u64>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct StallWatchdog {
    tracked: HashMap<String, TrackedState>,
}

impl StallWatchdog {
    pub fn evaluate(&mut self, now_ms: u64, tasks: &[WatchdogTaskSnapshot]) -> Vec<WatchdogAction> {
        let mut actions = Vec::new();

        // Count productive downloading siblings per host first.
        let mut productive_by_host: HashMap<&str, usize> = HashMap::new();
        for t in tasks {
            if t.state == "downloading" && t.speed_bps >= DEAD_STREAM_SPEED_THRESHOLD_BPS {
                *productive_by_host.entry(t.host.as_str()).or_insert(0) += 1;
            }
        }

        let active_ids: std::collections::HashSet<&str> =
            tasks.iter().map(|t| t.task_id.as_str()).collect();
        self.tracked.retain(|id, _| active_ids.contains(id.as_str()));

        for t in tasks {
            if t.legitimately_waiting
                || !matches!(
                    t.state.as_str(),
                    "queued" | "resolving" | "preflight" | "downloading" | "retrying"
                )
            {
                self.tracked.remove(&t.task_id);
                continue;
            }

            let entry = self.tracked.entry(t.task_id.clone()).or_insert_with(|| TrackedState {
                state: t.state.clone(),
                entered_at_ms: now_ms,
                last_warn_at_ms: None,
                low_speed_since_ms: None,
            });
            if entry.state != t.state {
                entry.state = t.state.clone();
                entry.entered_at_ms = now_ms;
                entry.last_warn_at_ms = None;
                entry.low_speed_since_ms = None;
            }

            let elapsed_ms = now_ms.saturating_sub(entry.entered_at_ms);

            // 1. Startup stall warning (>= 15s with zero bytes in active state).
            let startup_stalled = if t.state == "downloading" {
                t.completed_bytes == 0 && t.speed_bps <= 0.0
            } else {
                true
            };
            if startup_stalled && elapsed_ms >= STARTUP_STALL_WARN_MS {
                let due = entry
                    .last_warn_at_ms
                    .is_none_or(|last| now_ms.saturating_sub(last) >= STARTUP_STALL_REPEAT_MS);
                if due {
                    entry.last_warn_at_ms = Some(now_ms);
                    actions.push(WatchdogAction::EmitStartupStallWarning {
                        task_id: t.task_id.clone(),
                        state: t.state.clone(),
                        elapsed_ms,
                    });
                }
            }

            // 2. Dead-stream single-retry restart (< 0.5 MB/s sustained while sibling streams move).
            // ORCH-G6: Strictly preserves host concurrency ceiling.
            if t.state == "downloading" {
                let siblings = productive_by_host.get(t.host.as_str()).copied().unwrap_or(0);
                if t.speed_bps < DEAD_STREAM_SPEED_THRESHOLD_BPS && siblings >= 1 {
                    let since = *entry.low_speed_since_ms.get_or_insert(now_ms);
                    if now_ms.saturating_sub(since) >= DEAD_STREAM_GRACE_MS
                        && t.stall_restart_count < MAX_DEAD_STREAM_RESTARTS
                    {
                        entry.low_speed_since_ms = None;
                        actions.push(WatchdogAction::RestartDeadStreamOnce {
                            task_id: t.task_id.clone(),
                            host: t.host.clone(),
                            productive_siblings: siblings,
                            preserve_host_ceiling: true,
                        });
                    }
                } else {
                    entry.low_speed_since_ms = None;
                }
            }
        }

        actions
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dead_stream_restarts_once_and_preserves_host_ceiling() {
        let mut wd = StallWatchdog::default();
        let snap = |restarts: u32| {
            vec![
                WatchdogTaskSnapshot {
                    task_id: "fast".into(),
                    host: "datanodes.to".into(),
                    state: "downloading".into(),
                    completed_bytes: 5_000_000,
                    speed_bps: 4.0 * 1024.0 * 1024.0,
                    legitimately_waiting: false,
                    has_started_streaming: true,
                    stall_restart_count: 0,
                },
                WatchdogTaskSnapshot {
                    task_id: "slow".into(),
                    host: "datanodes.to".into(),
                    state: "downloading".into(),
                    completed_bytes: 1_024,
                    speed_bps: 100.0 * 1024.0,
                    legitimately_waiting: false,
                    has_started_streaming: true,
                    stall_restart_count: restarts,
                },
            ]
        };

        assert!(wd.evaluate(1_000, &snap(0)).is_empty());
        assert!(wd.evaluate(15_000, &snap(0)).is_empty());
        let acts = wd.evaluate(22_000, &snap(0));
        assert_eq!(
            acts,
            vec![WatchdogAction::RestartDeadStreamOnce {
                task_id: "slow".into(),
                host: "datanodes.to".into(),
                productive_siblings: 1,
                preserve_host_ceiling: true,
            }]
        );
        // After the single restart, no second stall restart is emitted.
        assert!(wd.evaluate(60_000, &snap(1)).is_empty());
    }
}

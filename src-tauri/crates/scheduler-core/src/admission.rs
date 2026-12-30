//! Multi-tier Admission Gate & Canonical `QueueWait` Decisions.
//!
//! Enforces exact admission precedence:
//! 1. Global: `engine_paused`, `!auto_start` (for non-explicitly-started queued tasks).
//! 2. Queue: `!enabled || paused`, `!queue_in_window` (overnight wrap supported),
//!    and optional opt-in `queue.max_active` (disabled when `None`).
//! 3. Schedule / Retry timer: `scheduled_at_ms > now_ms` (`free_limit` / `scheduled`),
//!    `not_before_at_ms > now_ms` (`retry_backoff`).
//! 4. Global concurrency: `active_downloads >= max_concurrent` (`download_slot`).
//! 5. Host / Provider / Account: loopback exempt (`localhost`, `127.0.0.1`, `::1`, `0.0.0.0`),
//!    persisted `host_cooldown_until_ms`, `CircuitBreaker::try_admit(now_ms)` (single-canary),
//!    effective host/provider concurrency width, and optional per-account cap.

use crate::bandwidth::{effective_global_limit_bps, hour_in_window, BandwidthProfileRule};
use crate::fairness::{FairnessCandidate, FairnessGroup, WdrrFairness};
use crate::host_control::HostController;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;

pub fn is_loopback_host(host: &str) -> bool {
    matches!(
        host.trim().to_ascii_lowercase().as_str(),
        "localhost" | "127.0.0.1" | "::1" | "[::1]" | "0.0.0.0"
    )
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct QueueRule {
    pub id: String,
    pub name: String,
    pub enabled: bool,
    pub paused: bool,
    pub start_hour: Option<u8>,
    pub end_hour: Option<u8>,
    /// Optional opt-in per-queue concurrency cap (new behavior; disabled when `None`).
    pub max_active: Option<usize>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct QueuedTaskInput {
    pub task_id: String,
    pub host: String,
    pub route_id: String,
    pub queue_id: String,
    pub provider: String,
    pub account_ref: Option<String>,
    pub priority: i32,
    pub queue_order: i64,
    pub insertion_seq: u64,
    pub failure_streak: u32,
    /// True when the user explicitly clicked Start/Resume/Retry (bypasses `auto_start = false`).
    pub explicitly_started: bool,
    pub scheduled_at_ms: Option<u64>,
    pub waits_for_free_limit: bool,
    pub not_before_at_ms: Option<u64>,
    pub provider_max_concurrent: Option<usize>,
    pub account_max_concurrent: Option<usize>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ActiveTaskInput {
    pub task_id: String,
    pub host: String,
    pub route_id: String,
    pub queue_id: String,
    pub provider: String,
    pub account_ref: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WorldState {
    pub engine_paused: bool,
    pub auto_start: bool,
    pub max_concurrent: usize,
    pub local_hour: u8,
    pub speed_limit_enabled: bool,
    pub speed_limit_val_mb_s: f64,
    pub queues: HashMap<String, QueueRule>,
    pub bandwidth_profiles: Vec<BandwidthProfileRule>,
    /// Persisted cross-process host cooldown deadlines (`host -> cooldown_until_ms`).
    pub persisted_host_cooldowns_ms: HashMap<String, u64>,
    /// Persisted cross-process host concurrency ceilings (`host -> verified_ceiling`): widths that worked, not caps.
    pub persisted_host_ceilings: HashMap<String, usize>,
    pub active_tasks: Vec<ActiveTaskInput>,
    pub queued_tasks: Vec<QueuedTaskInput>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct QueueWait {
    pub code: String,
    pub label: String,
    pub until_ms: Option<u64>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub enum Directive {
    DispatchDownload {
        task_id: String,
        host: String,
        route_id: String,
        is_canary: bool,
    },
    Hold {
        task_id: String,
        wait: QueueWait,
    },
    SetGlobalBandwidth {
        limit_bps: Option<u64>,
    },
    WakeAt {
        at_ms: u64,
    },
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ReconcilePlan {
    pub directives: Vec<Directive>,
    pub waits: HashMap<String, QueueWait>,
    pub dispatched_ids: Vec<String>,
    pub global_bandwidth_bps: Option<u64>,
    pub next_wakeup_ms: Option<u64>,
}

/// Run one deterministic level-triggered admission pass over `world` at `now_ms`.
pub fn reconcile_admission(
    now_ms: u64,
    world: &WorldState,
    hosts: &mut HashMap<(String, String), HostController>,
    fairness: &mut WdrrFairness,
) -> ReconcilePlan {
    let mut directives = Vec::new();
    let mut waits: HashMap<String, QueueWait> = HashMap::new();
    let mut dispatched_ids = Vec::new();
    let mut next_wakeup_ms: Option<u64> = None;

    let mut note_wake = |at_ms: u64| {
        if at_ms > now_ms {
            next_wakeup_ms = Some(match next_wakeup_ms {
                Some(cur) => cur.min(at_ms),
                None => at_ms,
            });
        }
    };

    let global_bandwidth_bps = effective_global_limit_bps(
        world.speed_limit_enabled,
        world.speed_limit_val_mb_s,
        &world.bandwidth_profiles,
        world.local_hour,
    );
    directives.push(Directive::SetGlobalBandwidth {
        limit_bps: global_bandwidth_bps,
    });

    // Track live counts (starting from already-active tasks, incremented as we dispatch).
    let mut active_total = world.active_tasks.len();
    let mut active_by_queue: HashMap<String, usize> = HashMap::new();
    let mut active_by_host: HashMap<(String, String), usize> = HashMap::new();
    let mut active_by_account: HashMap<String, usize> = HashMap::new();
    for a in &world.active_tasks {
        *active_by_queue.entry(a.queue_id.clone()).or_insert(0) += 1;
        *active_by_host
            .entry((a.host.to_ascii_lowercase(), a.route_id.clone()))
            .or_insert(0) += 1;
        if let Some(ref acct) = a.account_ref {
            *active_by_account.entry(acct.clone()).or_insert(0) += 1;
        }
    }

    // Rank queued candidates using Two-Level WDRR + Penalty Box.
    let mut by_id: HashMap<&str, &QueuedTaskInput> = HashMap::new();
    let mut fairness_inputs = Vec::with_capacity(world.queued_tasks.len());
    for t in &world.queued_tasks {
        by_id.insert(t.task_id.as_str(), t);
        fairness_inputs.push(FairnessCandidate {
            task_id: t.task_id.clone(),
            group: FairnessGroup::new(t.queue_id.clone(), t.host.to_ascii_lowercase()),
            base_priority: -t.priority,
            queue_order: t.queue_order,
            insertion_seq: t.insertion_seq,
            failure_streak: t.failure_streak,
        });
    }
    let ordered_ids = fairness.order_candidates(&fairness_inputs);

    let max_concurrent = world.max_concurrent.max(1);

    for task_id in ordered_ids {
        let Some(task) = by_id.get(task_id.as_str()).copied() else {
            continue;
        };

        // 1. Global pause / auto_start gate.
        if world.engine_paused {
            let wait = QueueWait {
                code: "engine_paused".into(),
                label: "All downloads paused".into(),
                until_ms: None,
            };
            waits.insert(task.task_id.clone(), wait.clone());
            directives.push(Directive::Hold {
                task_id: task.task_id.clone(),
                wait,
            });
            continue;
        }
        if !world.auto_start && !task.explicitly_started {
            let wait = QueueWait {
                code: "auto_start_off".into(),
                label: "Waiting for you to start it".into(),
                until_ms: None,
            };
            waits.insert(task.task_id.clone(), wait.clone());
            directives.push(Directive::Hold {
                task_id: task.task_id.clone(),
                wait,
            });
            continue;
        }

        // 2. Queue enabled/paused, time window, and optional opt-in max_active.
        if let Some(queue) = world.queues.get(&task.queue_id) {
            if !queue.enabled || queue.paused {
                let wait = QueueWait {
                    code: "queue_paused".into(),
                    label: format!("Queue \"{}\" is paused", queue.name),
                    until_ms: None,
                };
                waits.insert(task.task_id.clone(), wait.clone());
                directives.push(Directive::Hold {
                    task_id: task.task_id.clone(),
                    wait,
                });
                continue;
            }
            if !hour_in_window(world.local_hour, queue.start_hour, queue.end_hour) {
                let wait = QueueWait {
                    code: "queue_window".into(),
                    label: format!("Waiting for queue \"{}\" hours", queue.name),
                    until_ms: None,
                };
                waits.insert(task.task_id.clone(), wait.clone());
                directives.push(Directive::Hold {
                    task_id: task.task_id.clone(),
                    wait,
                });
                continue;
            }
            if let Some(q_cap) = queue.max_active {
                let cur_q = active_by_queue.get(&task.queue_id).copied().unwrap_or(0);
                if cur_q >= q_cap.max(1) {
                    let wait = QueueWait {
                        code: "queue_limit".into(),
                        label: format!("Waiting for queue \"{}\" slot", queue.name),
                        until_ms: None,
                    };
                    waits.insert(task.task_id.clone(), wait.clone());
                    directives.push(Directive::Hold {
                        task_id: task.task_id.clone(),
                        wait,
                    });
                    continue;
                }
            }
        }

        // 3. Schedule / Retry timer.
        if let Some(sched_ms) = task.scheduled_at_ms {
            if sched_ms > now_ms {
                note_wake(sched_ms);
                let wait = QueueWait {
                    code: if task.waits_for_free_limit {
                        "free_limit".into()
                    } else {
                        "scheduled".into()
                    },
                    label: if task.waits_for_free_limit {
                        "Waiting for the free limit to end".into()
                    } else {
                        "Scheduled".into()
                    },
                    until_ms: Some(sched_ms),
                };
                waits.insert(task.task_id.clone(), wait.clone());
                directives.push(Directive::Hold {
                    task_id: task.task_id.clone(),
                    wait,
                });
                continue;
            }
        }
        if let Some(nb_ms) = task.not_before_at_ms {
            if nb_ms > now_ms {
                note_wake(nb_ms);
                let wait = QueueWait {
                    code: "retry_backoff".into(),
                    label: "Waiting before retry".into(),
                    until_ms: Some(nb_ms),
                };
                waits.insert(task.task_id.clone(), wait.clone());
                directives.push(Directive::Hold {
                    task_id: task.task_id.clone(),
                    wait,
                });
                continue;
            }
        }

        // 4. Global concurrency cap (`maxConcurrent`).
        if active_total >= max_concurrent {
            let wait = QueueWait {
                code: "download_slot".into(),
                label: "Waiting for a download slot".into(),
                until_ms: None,
            };
            waits.insert(task.task_id.clone(), wait.clone());
            directives.push(Directive::Hold {
                task_id: task.task_id.clone(),
                wait,
            });
            continue;
        }

        // 5. Host / Provider / Account limits (loopback exempt from host cooldowns & caps).
        let host_lower = task.host.to_ascii_lowercase();
        let loopback = is_loopback_host(&host_lower);
        let mut is_canary = false;

        if !loopback && !host_lower.is_empty() {
            if let Some(&cd_until) = world.persisted_host_cooldowns_ms.get(&host_lower) {
                if cd_until > now_ms {
                    note_wake(cd_until);
                    let wait = QueueWait {
                        code: "host_cooldown".into(),
                        label: format!("{host_lower} cooling down"),
                        until_ms: Some(cd_until),
                    };
                    waits.insert(task.task_id.clone(), wait.clone());
                    directives.push(Directive::Hold {
                        task_id: task.task_id.clone(),
                        wait,
                    });
                    continue;
                }
            }

            let key = (host_lower.clone(), task.route_id.clone());
            let ctrl = hosts.entry(key.clone()).or_default();
            // As in `engine/limits.py` `item_admission_limit`: a stored width is proof of more, never a cap.
            // It only counts until this run has seen the host itself.
            if let Some(&proven) = world.persisted_host_ceilings.get(&host_lower) {
                if ctrl.data_ctrl.samples == 0 {
                    ctrl.data_ctrl.limit = ctrl.data_ctrl.limit.max(proven as f64).min(ctrl.data_ctrl.max_limit);
                }
            }
            let (admitted, wait_ms, canary) = ctrl.data_cb.try_admit(now_ms);
            if !admitted {
                let until = now_ms.saturating_add(wait_ms.max(250));
                note_wake(until);
                let wait = QueueWait {
                    code: "host_cooldown".into(),
                    label: format!("{host_lower} cooling down"),
                    until_ms: Some(until),
                };
                waits.insert(task.task_id.clone(), wait.clone());
                directives.push(Directive::Hold {
                    task_id: task.task_id.clone(),
                    wait,
                });
                continue;
            }
            is_canary = canary;

            let cur_host = active_by_host.get(&key).copied().unwrap_or(0);
            let mut host_cap = ctrl.data_ctrl.effective_width().max(1);
            if let Some(p_cap) = task.provider_max_concurrent {
                host_cap = host_cap.min(p_cap.max(1));
            }
            if is_canary {
                host_cap = 1;
            }
            if cur_host >= host_cap {
                // Undo canary reservation if host width prevented dispatch.
                if is_canary {
                    ctrl.data_cb.canary_in_flight = false;
                }
                let wait = QueueWait {
                    code: "host_slot".into(),
                    label: format!("Waiting for a {host_lower} slot"),
                    until_ms: None,
                };
                waits.insert(task.task_id.clone(), wait.clone());
                directives.push(Directive::Hold {
                    task_id: task.task_id.clone(),
                    wait,
                });
                continue;
            }
        }

        if let (Some(ref acct), Some(acct_cap)) = (&task.account_ref, task.account_max_concurrent) {
            let cur_acct = active_by_account.get(acct).copied().unwrap_or(0);
            if cur_acct >= acct_cap.max(1) {
                if is_canary {
                    if let Some(ctrl) = hosts.get_mut(&(host_lower.clone(), task.route_id.clone())) {
                        ctrl.data_cb.canary_in_flight = false;
                    }
                }
                let wait = QueueWait {
                    code: "account_slot".into(),
                    label: "Waiting for an account slot".into(),
                    until_ms: None,
                };
                waits.insert(task.task_id.clone(), wait.clone());
                directives.push(Directive::Hold {
                    task_id: task.task_id.clone(),
                    wait,
                });
                continue;
            }
        }

        // Admitted!
        active_total += 1;
        *active_by_queue.entry(task.queue_id.clone()).or_insert(0) += 1;
        *active_by_host
            .entry((host_lower.clone(), task.route_id.clone()))
            .or_insert(0) += 1;
        if let Some(ref acct) = task.account_ref {
            *active_by_account.entry(acct.clone()).or_insert(0) += 1;
        }
        dispatched_ids.push(task.task_id.clone());
        directives.push(Directive::DispatchDownload {
            task_id: task.task_id.clone(),
            host: host_lower,
            route_id: task.route_id.clone(),
            is_canary,
        });
    }

    if let Some(at_ms) = next_wakeup_ms {
        directives.push(Directive::WakeAt { at_ms });
    }

    ReconcilePlan {
        directives,
        waits,
        dispatched_ids,
        global_bandwidth_bps,
        next_wakeup_ms,
    }
}

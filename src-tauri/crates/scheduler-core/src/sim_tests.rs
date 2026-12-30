//! 10,000-tick deterministic virtual-clock chaos & guardrail simulator (`ORCH-G3`–`ORCH-G6`).

use crate::admission::{ActiveTaskInput, QueueRule, QueuedTaskInput, WorldState};
use crate::bandwidth::{effective_global_limit_bps, BandwidthProfileRule};
use crate::fsm::TaskFsmState;
use crate::host_control::CircuitState;
use crate::watchdog::{WatchdogAction, WatchdogTaskSnapshot};
use crate::{is_legal_state_transition, LocalFaultKind, SchedulerEngine};
use std::collections::HashMap;

/// Deterministic SplitMix64 PRNG (zero external crates, zero OS entropy).
struct SplitMix64(u64);

impl SplitMix64 {
    fn next_u64(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9e3779b97f4a7c15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xbf58476d1ce4e5b9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94d049bb133111eb);
        z ^ (z >> 31)
    }

    fn next_unit_f64(&mut self) -> f64 {
        ((self.next_u64() >> 11) as f64) / ((1u64 << 53) as f64)
    }

    fn gen_range(&mut self, upper: usize) -> usize {
        (self.next_u64() as usize) % upper.max(1)
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct SimSummary {
    completed: usize,
    dispatches: usize,
    refusals: usize,
    local_faults: usize,
    stall_restarts: usize,
    trace_hash: u64,
}

fn fnv1a_mix(hash: u64, bytes: &[u8]) -> u64 {
    let mut h = hash;
    for &b in bytes {
        h ^= u64::from(b);
        h = h.wrapping_mul(0x100000001b3);
    }
    h
}

fn run_seeded_sim(seed: u64, ticks: usize) -> SimSummary {
    let mut rng = SplitMix64(seed);
    let mut engine = SchedulerEngine::new();
    let hosts = ["cdn-a.test", "cdn-b.test", "cdn-c.test", "127.0.0.1"];
    let mut queued: Vec<QueuedTaskInput> = Vec::new();
    let mut active: Vec<(ActiveTaskInput, u64, bool, u32)> = Vec::new(); // (task, finish_ms, stalled, stall_restarts)

    let mut queues = HashMap::new();
    queues.insert(
        "default".to_string(),
        QueueRule {
            id: "default".into(),
            name: "Default".into(),
            enabled: true,
            paused: false,
            start_hour: None,
            end_hour: None,
            max_active: None,
        },
    );
    queues.insert(
        "night".to_string(),
        QueueRule {
            id: "night".into(),
            name: "Night".into(),
            enabled: true,
            paused: false,
            start_hour: Some(22),
            end_hour: Some(6),
            max_active: Some(2),
        },
    );

    let bw_profiles = vec![BandwidthProfileRule {
        id: "night-cap".into(),
        scope: "global".into(),
        target_id: None,
        limit_bps: 4 * 1024 * 1024,
        enabled: true,
        start_hour: Some(22),
        end_hour: Some(6),
    }];

    let mut next_id = 1u64;
    let mut completed = 0usize;
    let mut dispatches = 0usize;
    let mut refusals = 0usize;
    let mut local_faults = 0usize;
    let mut stall_restarts = 0usize;
    let mut trace_hash = 0xcbf29ce484222325u64;

    for tick in 0..ticks {
        let now_ms = (tick as u64) * 500;
        let local_hour = ((tick / 400) % 24) as u8;

        // Periodically inject new work (bounded per default-queue backlog so parked
        // night-window tasks never starve daytime arrivals).
        let default_queued = queued.iter().filter(|q| q.queue_id == "default").count();
        if tick % 5 == 0 && default_queued < 30 && queued.len() < 80 {
            let host = hosts[rng.gen_range(hosts.len())];
            let qid = if next_id % 7 == 0 { "night" } else { "default" };
            let sched = if next_id % 19 == 0 {
                Some(now_ms + 3_000)
            } else {
                None
            };
            queued.push(QueuedTaskInput {
                task_id: format!("t-{next_id}"),
                host: host.into(),
                route_id: "direct".into(),
                queue_id: qid.into(),
                provider: "generic".into(),
                account_ref: None,
                priority: (rng.gen_range(3) as i32) - 1,
                queue_order: next_id as i64,
                insertion_seq: next_id,
                failure_streak: 0,
                explicitly_started: true,
                scheduled_at_ms: sched,
                waits_for_free_limit: false,
                not_before_at_ms: None,
                provider_max_concurrent: Some(3),
                account_max_concurrent: None,
            });
            next_id += 1;
        }

        // Complete or fault finishing active tasks.
        let mut still_active = Vec::with_capacity(active.len());
        for (a, finish_ms, stalled, restarts) in active.drain(..) {
            if now_ms >= finish_ms {
                let roll = rng.next_unit_f64();
                if roll < 0.08 && a.host != "127.0.0.1" {
                    // Explicit host 429 refusal.
                    refusals += 1;
                    let delay = engine.record_host_refusal(
                        &a.host,
                        &a.route_id,
                        now_ms,
                        Some(2.0),
                        rng.next_unit_f64(),
                    );
                    queued.push(QueuedTaskInput {
                        task_id: a.task_id,
                        host: a.host,
                        route_id: a.route_id,
                        queue_id: a.queue_id,
                        provider: a.provider,
                        account_ref: a.account_ref,
                        priority: 0,
                        queue_order: 0,
                        insertion_seq: next_id,
                        failure_streak: 1,
                        explicitly_started: true,
                        scheduled_at_ms: None,
                        waits_for_free_limit: false,
                        not_before_at_ms: Some(now_ms + delay),
                        provider_max_concurrent: Some(3),
                        account_max_concurrent: None,
                    });
                    next_id += 1;
                } else if roll < 0.12 {
                    // Local fault (ENOSPC / CoreUnavailable) — must not trip host breaker.
                    local_faults += 1;
                    engine.record_local_fault(&a.host, &a.route_id, LocalFaultKind::DiskFullEnospc);
                } else {
                    completed += 1;
                    engine.record_host_success(&a.host, &a.route_id, now_ms, 0.0, 1);
                }
            } else {
                still_active.push((a, finish_ms, stalled, restarts));
            }
        }
        active = still_active;

        // Run stall watchdog every 4 ticks (2s).
        if tick % 4 == 0 && !active.is_empty() {
            let snaps: Vec<WatchdogTaskSnapshot> = active
                .iter()
                .map(|(a, _, stalled, restarts)| WatchdogTaskSnapshot {
                    task_id: a.task_id.clone(),
                    host: a.host.clone(),
                    state: "downloading".into(),
                    completed_bytes: 65_536,
                    speed_bps: if *stalled { 10_000.0 } else { 4_000_000.0 },
                    legitimately_waiting: false,
                    has_started_streaming: true,
                    stall_restart_count: *restarts,
                })
                .collect();
            let wd_actions = engine.evaluate_watchdog(now_ms, &snaps);
            for act in wd_actions {
                if let WatchdogAction::RestartDeadStreamOnce {
                    task_id,
                    preserve_host_ceiling,
                    ..
                } = act
                {
                    assert!(preserve_host_ceiling);
                    stall_restarts += 1;
                    if let Some(pos) = active.iter().position(|(a, _, _, _)| a.task_id == task_id) {
                        active[pos].2 = false;
                        active[pos].3 += 1;
                    }
                }
            }
        }

        // Reconcile admission.
        let world = WorldState {
            engine_paused: false,
            auto_start: true,
            max_concurrent: 6,
            local_hour,
            speed_limit_enabled: true,
            speed_limit_val_mb_s: 10.0,
            queues: queues.clone(),
            bandwidth_profiles: bw_profiles.clone(),
            persisted_host_cooldowns_ms: HashMap::new(),
            persisted_host_ceilings: HashMap::new(),
            active_tasks: active.iter().map(|(a, _, _, _)| a.clone()).collect(),
            queued_tasks: queued.clone(),
        };
        let plan = engine.reconcile(now_ms, &world);

        // Verify global concurrency invariant strictly never exceeded.
        assert!(active.len() + plan.dispatched_ids.len() <= world.max_concurrent);

        // Verify global bandwidth rule matches overnight window.
        let expected_bw = effective_global_limit_bps(true, 10.0, &bw_profiles, local_hour);
        assert_eq!(plan.global_bandwidth_bps, expected_bw);

        for id in &plan.dispatched_ids {
            dispatches += 1;
            trace_hash = fnv1a_mix(trace_hash, id.as_bytes());
            if let Some(pos) = queued.iter().position(|q| &q.task_id == id) {
                let q = queued.remove(pos);
                let stalled = rng.next_unit_f64() < 0.05;
                let dur = if stalled {
                    30_000
                } else {
                    1_500 + (rng.gen_range(5) as u64) * 500
                };
                active.push((
                    ActiveTaskInput {
                        task_id: q.task_id,
                        host: q.host,
                        route_id: q.route_id,
                        queue_id: q.queue_id,
                        provider: q.provider,
                        account_ref: q.account_ref,
                    },
                    now_ms + dur,
                    stalled,
                    0,
                ));
            }
        }
    }

    SimSummary {
        completed,
        dispatches,
        refusals,
        local_faults,
        stall_restarts,
        trace_hash,
    }
}

#[test]
fn ten_thousand_tick_simulator_is_byte_identical_across_seeds() {
    for seed in [0xDEAD_BEEF_u64, 0xCAFE_BABE_u64, 0x1337_C0DE_u64] {
        let a = run_seeded_sim(seed, 10_000);
        let b = run_seeded_sim(seed, 10_000);
        assert_eq!(a, b, "same seed {seed:#x} must produce identical trace");
        assert!(a.completed > 800, "simulator must make strong forward progress: {a:?}");
        assert!(a.dispatches >= a.completed);
    }
}

#[test]
fn local_faults_never_trip_host_breaker_or_shrink_width() {
    let mut engine = SchedulerEngine::new();
    let key = ("cdn.example.com".to_string(), "direct".to_string());
    let initial_width = engine.hosts.entry(key.clone()).or_default().data_ctrl.effective_width();

    for kind in [
        LocalFaultKind::PausedByUser,
        LocalFaultKind::CanceledByUser,
        LocalFaultKind::NeedsUser,
        LocalFaultKind::CoreUnavailable,
        LocalFaultKind::DiskFullEnospc,
        LocalFaultKind::VpnDisconnected,
    ] {
        for _ in 0..10 {
            engine.record_local_fault("cdn.example.com", "direct", kind);
        }
    }

    let ctrl = &engine.hosts[&key];
    assert_eq!(ctrl.data_cb.state, CircuitState::Closed);
    assert_eq!(ctrl.data_cb.consecutive_failures, 0);
    assert_eq!(ctrl.data_ctrl.effective_width(), initial_width);
}

#[test]
fn stall_restart_never_shrinks_host_concurrency_ceiling() {
    let mut engine = SchedulerEngine::new();
    let key = ("datanodes.to".to_string(), "direct".to_string());
    let initial_width = engine
        .hosts
        .entry(key.clone())
        .or_default()
        .data_ctrl
        .effective_width();

    let snaps = |restarts: u32| {
        vec![
            WatchdogTaskSnapshot {
                task_id: "sibling-fast".into(),
                host: "datanodes.to".into(),
                state: "downloading".into(),
                completed_bytes: 10_000_000,
                speed_bps: 5.0 * 1024.0 * 1024.0,
                legitimately_waiting: false,
                has_started_streaming: true,
                stall_restart_count: 0,
            },
            WatchdogTaskSnapshot {
                task_id: "stalled-one".into(),
                host: "datanodes.to".into(),
                state: "downloading".into(),
                completed_bytes: 4096,
                speed_bps: 20_000.0,
                legitimately_waiting: false,
                has_started_streaming: true,
                stall_restart_count: restarts,
            },
        ]
    };

    assert!(engine.evaluate_watchdog(0, &snaps(0)).is_empty());
    let actions = engine.evaluate_watchdog(25_000, &snaps(0));
    assert_eq!(actions.len(), 1);
    assert!(matches!(
        &actions[0],
        WatchdogAction::RestartDeadStreamOnce {
            task_id,
            preserve_host_ceiling: true,
            ..
        } if task_id == "stalled-one"
    ));
    assert_eq!(
        engine.hosts[&key].data_ctrl.effective_width(),
        initial_width,
        "ORCH-G6: stall restart must never shrink host concurrency ceiling"
    );
    assert_eq!(engine.hosts[&key].data_cb.state, CircuitState::Closed);
    // Second stall on same task must not restart again.
    assert!(engine.evaluate_watchdog(60_000, &snaps(1)).is_empty());
}

#[test]
fn strict_state_transitions_protect_terminal_states_and_allow_link_refresh() {
    assert!(is_legal_state_transition(
        TaskFsmState::Downloading,
        TaskFsmState::Resolving
    ));
    assert!(!is_legal_state_transition(
        TaskFsmState::Completed,
        TaskFsmState::Downloading
    ));
    assert!(!is_legal_state_transition(
        TaskFsmState::FailedPermanent,
        TaskFsmState::Queued
    ));
}

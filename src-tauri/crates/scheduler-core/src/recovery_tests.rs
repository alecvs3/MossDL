//! A host that refused gets its width back, and its one test download never stays reserved.
use crate::admission::{ActiveTaskInput, QueuedTaskInput, ReconcilePlan, WorldState};
use crate::host_control::CircuitState;
use crate::SchedulerEngine;
use std::collections::HashMap;

const HOST: &str = "cdn.example.com";
const MB: f64 = 1_048_576.0;

fn queued(id: &str) -> QueuedTaskInput {
    QueuedTaskInput {
        task_id: id.into(), host: HOST.into(), route_id: "direct".into(), queue_id: "default".into(), provider: "generic".into(),
        account_ref: None, priority: 0, queue_order: 0, insertion_seq: 0, failure_streak: 0, explicitly_started: true,
        scheduled_at_ms: None, waits_for_free_limit: false, not_before_at_ms: None, provider_max_concurrent: None, account_max_concurrent: None,
    }
}

fn world(active: usize, waiting: usize) -> WorldState {
    let running = |i| ActiveTaskInput {
        task_id: format!("run-{i}"), host: HOST.into(), route_id: "direct".into(), queue_id: "default".into(),
        provider: "generic".into(), account_ref: None,
    };
    WorldState {
        engine_paused: false, auto_start: true, max_concurrent: 20, local_hour: 12, speed_limit_enabled: false, speed_limit_val_mb_s: 0.0,
        queues: HashMap::new(), bandwidth_profiles: vec![], persisted_host_cooldowns_ms: HashMap::new(), persisted_host_ceilings: HashMap::new(),
        active_tasks: (0..active).map(running).collect(), queued_tasks: (0..waiting).map(|i| queued(&format!("q-{i}"))).collect(),
    }
}

fn width(engine: &SchedulerEngine) -> usize {
    engine.hosts[&(HOST.to_string(), "direct".to_string())].data_ctrl.effective_width()
}

fn state(engine: &SchedulerEngine) -> CircuitState {
    engine.hosts[&(HOST.to_string(), "direct".to_string())].data_cb.state
}

fn started(plan: &ReconcilePlan) -> usize {
    plan.dispatched_ids.len()
}

/// Refused once, and the wait is over.
fn refused() -> (SchedulerEngine, u64) {
    let mut engine = SchedulerEngine::new();
    let wait = engine.record_host_refusal(HOST, "direct", 1_000, None, 0.0);
    (engine, 1_000 + wait)
}

#[test]
fn a_halved_width_grows_again_with_downloads_that_finish() {
    let (mut engine, mut now) = refused();
    assert_eq!(width(&engine), 2);
    for _ in 0..40 {
        now += 1_000;
        let active = width(&engine);
        engine.record_host_success(HOST, "direct", now, 2.0 * MB * active as f64, active);
    }
    assert!(width(&engine) >= 4, "stuck at {}", width(&engine));
}

#[test]
fn an_extra_download_that_adds_no_speed_does_not_widen_the_host_further() {
    let (mut engine, now) = refused();
    for _ in 0..40 {
        let active = width(&engine);
        engine.record_host_success(HOST, "direct", now, 5.0 * MB, active);
    }
    assert_eq!(width(&engine), 3);
}

#[test]
fn a_stored_width_of_one_does_not_hold_a_host_at_one() {
    let mut engine = SchedulerEngine::new();
    let mut now = world(0, 10);
    now.persisted_host_ceilings.insert(HOST.into(), 1);
    assert_eq!(started(&engine.reconcile(5_000, &now)), 4);
}

#[test]
fn a_stored_width_above_the_default_is_the_start_until_the_host_was_measured() {
    let mut engine = SchedulerEngine::new();
    let mut now = world(0, 10);
    now.persisted_host_ceilings.insert(HOST.into(), 6);
    assert_eq!(started(&engine.reconcile(5_000, &now)), 6);
    let wait = engine.record_host_refusal(HOST, "direct", 6_000, None, 0.0);
    engine.record_host_success(HOST, "direct", 6_000 + wait, 0.0, 1);
    assert_eq!(started(&engine.reconcile(7_000 + wait, &now)), 3);
}

#[test]
fn a_download_finishing_during_the_wait_does_not_end_it() {
    let (mut engine, until) = refused();
    engine.record_host_success(HOST, "direct", until - 1, MB, 1);
    assert_eq!(state(&engine), CircuitState::Open);
    engine.record_host_success(HOST, "direct", until, MB, 1);
    assert_eq!(state(&engine), CircuitState::Closed);
}

#[test]
fn a_long_test_download_that_keeps_moving_opens_the_host() {
    let (mut engine, until) = refused();
    assert_eq!(started(&engine.reconcile(until, &world(0, 5))), 1);
    assert_eq!(started(&engine.reconcile(until + 1_000, &world(1, 5))), 0);
    engine.record_host_progress(HOST, "direct", until + 1_000);
    assert_eq!(state(&engine), CircuitState::HalfOpen);
    engine.record_host_progress(HOST, "direct", until + 10_000);
    assert_eq!(started(&engine.reconcile(until + 10_000, &world(1, 5))), 1);
}

#[test]
fn a_test_download_that_ends_without_a_verdict_lets_the_next_one_try() {
    let (mut engine, until) = refused();
    assert_eq!(started(&engine.reconcile(until, &world(0, 5))), 1);
    engine.release_canary(HOST, "direct");
    assert_eq!(started(&engine.reconcile(until + 1, &world(0, 5))), 1);
}

#[test]
fn an_account_without_a_free_slot_does_not_keep_the_test_download() {
    let (mut engine, until) = refused();
    let mut busy = world(0, 1);
    busy.queued_tasks[0].account_ref = Some("acc".into());
    busy.queued_tasks[0].account_max_concurrent = Some(1);
    busy.active_tasks.push(ActiveTaskInput {
        task_id: "other".into(), host: "elsewhere.example".into(), route_id: "direct".into(), queue_id: "default".into(),
        provider: "generic".into(), account_ref: Some("acc".into()),
    });
    assert_eq!(started(&engine.reconcile(until, &busy)), 0);
    assert_eq!(started(&engine.reconcile(until + 1, &world(0, 1))), 1);
}

#[test]
fn an_ordinary_failure_narrows_a_little_and_never_starts_a_wait() {
    let mut engine = SchedulerEngine::new();
    engine.record_transfer_failure(HOST, "direct");
    assert_eq!(width(&engine), 3);
    assert_eq!(state(&engine), CircuitState::Closed);
}

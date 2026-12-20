//! Comprehensive unit & virtual-clock chaos tests for the Rust orchestrator.

use serde_json::json;

use super::escalation::{
    classify_and_escalate, BlastRadius, EscalationAction, FailureSignal, FailureStage,
};
use super::fsm::{AttemptVector, ResolvedUrlLease, TaskFsmState, TaskRecord};
use super::host_control::{CircuitBreaker, CircuitState, DataPlaneController, GcraPacer, JitPipelineEstimator};
use super::Orchestrator;

fn make_task(id: &str, host: &str, pkg: &str, prio: i32) -> TaskRecord {
    TaskRecord {
        task_id: id.into(),
        source_host: host.into(),
        storage_host: String::new(),
        route_id: "direct".into(),
        package_key: pkg.into(),
        priority: prio,
        paused: false,
        state: TaskFsmState::Queued,
        lease_epoch: 0,
        lease_owner: None,
        lease_expires_at_ms: None,
        not_before_at_ms: 0,
        penalty_tier: 0,
        consecutive_failures: 0,
        attempts: AttemptVector::default(),
        url_lease: None,
        remaining_bytes: 2_000_000_000,
        speed_bps: 20_000_000.0,
        has_alternate_mirror: false,
        insertion_seq: 0,
    }
}

#[test]
fn single_canary_circuit_breaker_prevents_thundering_herd_and_honors_retry_after() {
    let mut cb = CircuitBreaker::default();
    let delay = cb.record_failure(10_000, Some(5.0), true, 0.5);
    assert!(delay >= 5_000 && delay <= 6_500, "Retry-After=5s should not become 300s blackout: {delay}");
    assert_eq!(cb.state, CircuitState::Open);
    assert!(!cb.try_admit(12_000).0);

    // At expiry, strictly ONE single-canary permit is admitted; all 24 peers wait.
    let (ok1, _, canary1) = cb.try_admit(10_000 + delay);
    assert!(ok1 && canary1);
    assert_eq!(cb.state, CircuitState::HalfOpen);
    let (ok2, _, canary2) = cb.try_admit(10_000 + delay);
    assert!(!ok2 && !canary2, "HalfOpen must block peers while canary is in flight");

    assert!(cb.record_success());
    assert_eq!(cb.state, CircuitState::Closed);
}

#[test]
fn gcra_paces_control_plane_and_decays_after_clean_streak() {
    let mut pacer = GcraPacer {
        base_emission_ms: 1_000,
        emission_ms: 1_000,
        burst_capacity: 2,
        ..Default::default()
    };
    assert!(pacer.try_admit(1_000).is_ok());
    assert!(pacer.try_admit(1_000).is_ok());
    assert!(pacer.try_admit(1_000).is_err(), "3rd instant burst must be paced");

    pacer.observe_rate_limit(2_000, Some(4.0));
    assert!(pacer.emission_ms >= 4_000);
    for _ in 0..5 {
        pacer.observe_success();
    }
    assert!(pacer.emission_ms < 4_000, "Clean streak must decay emission interval");
}

#[test]
fn data_plane_gradient2_aimd_ramps_only_with_marginal_gain_and_halves_on_congestion() {
    let mut dp = DataPlaneController::default();
    dp.limit = 2.0;
    dp.observe_window(Some(50.0), 40_000_000.0, 2);
    dp.observe_window(Some(52.0), 60_000_000.0, 2);
    assert_eq!(dp.effective_width(), 3, "Healthy window should ramp +1");

    // Adding stream 3 gave only +1% gain -> hold steady (no wasted sockets).
    dp.observe_window(Some(52.0), 60_500_000.0, 3);
    dp.observe_window(Some(52.0), 60_600_000.0, 3);
    assert_eq!(dp.effective_width(), 3, "Flat marginal goodput must hold width");

    dp.observe_congestion(true);
    assert_eq!(dp.effective_width(), 1, "Severe congestion halves width cleanly");
}

#[test]
fn jit_conwip_pull_triggers_lookahead_and_tightens_ttl_on_expiry() {
    let mut jit = JitPipelineEstimator::default();
    jit.observe_resolve_ms(8_000.0);
    let lead = jit.lead_time_ms();
    assert!(!jit.should_pull_resolve(4, 0, 4, Some(lead + 10_000.0)));
    assert!(jit.should_pull_resolve(4, 0, 4, Some(lead - 500.0)));
    assert!(!jit.should_pull_resolve(4, 2, 4, Some(1_000.0)), "Buffer cap B_max<=2 enforced");

    jit.observe_url_expired(40_000);
    assert!(jit.single_use_short_ttl);
    assert_eq!(jit.max_ready_buffer(4), 1);
}

#[test]
fn escalation_lattice_classifies_datanodes_robot_check_and_local_enospc() {
    let mut att = AttemptVector::default();
    let dn_sig = FailureSignal {
        stage: FailureStage::Resolve,
        http_status: Some(200),
        body_sig: r#"{"error":"The robot check did not go through. The page reloads for a new one.","reload":1}"#.into(),
        transport_err: String::new(),
        retry_after_s: None,
    };
    let dec = classify_and_escalate(&dn_sig, &mut att, false, false, false);
    assert_eq!(dec.action, EscalationAction::ReSolveCaptcha);
    assert!(dec.invalidate_url_lease);

    let disk_sig = FailureSignal {
        stage: FailureStage::Data,
        http_status: None,
        body_sig: String::new(),
        transport_err: "ENOSPC: No space left on device".into(),
        retry_after_s: None,
    };
    let disk_dec = classify_and_escalate(&disk_sig, &mut att, false, false, false);
    assert_eq!(disk_dec.action, EscalationAction::PauseForUser);
    assert_eq!(disk_dec.blast_radius, BlastRadius::LocalEnv);
}

#[test]
fn orchestrator_fencing_rejects_zombie_and_penalty_box_stops_flapper_starvation() {
    let orch = Orchestrator::default();
    orch.request("orchestrator_configure", &json!({"global_data_cap": 4, "global_resolve_cap": 1})).unwrap();
    let t_flapper = make_task("flapper", "datanodes.to", "pkg1", 10);
    let t_healthy = make_task("healthy", "datanodes.to", "pkg1", 0);
    orch.request("orchestrator_sync_task", &serde_json::to_value(&t_flapper).unwrap()).unwrap();
    orch.request("orchestrator_sync_task", &serde_json::to_value(&t_healthy).unwrap()).unwrap();

    // Reconcile admits flapper first (higher priority, both penalty_tier=0).
    let rec1 = orch.request("orchestrator_reconcile", &json!({"now_ms": 1000})).unwrap();
    let first_grant = &rec1["admit_resolve"][0];
    assert_eq!(first_grant["task_id"], "flapper");
    let epoch1 = first_grant["lease_epoch"].as_u64().unwrap();

    // Report a task-local failure on flapper -> drops to penalty_tier=1, epoch bumps to 2.
    let fail = orch.request("orchestrator_report_outcome", &json!({
        "task_id": "flapper",
        "lease_epoch": epoch1,
        "stage": "resolve",
        "host": "datanodes.to",
        "ok": false,
        "http_status": 403,
        "body_sig": "expired",
        "now_ms": 1500
    })).unwrap();
    assert_eq!(fail["accepted"], true);
    assert!(fail["lease_epoch"].as_u64().unwrap() > epoch1);

    // Zombie worker reporting late with old epoch1 MUST be rejected!
    let zombie = orch.request("orchestrator_report_outcome", &json!({
        "task_id": "flapper",
        "lease_epoch": epoch1,
        "stage": "resolve",
        "host": "datanodes.to",
        "ok": true,
        "now_ms": 2000
    })).unwrap();
    assert_eq!(zombie["accepted"], false);
    assert_eq!(zombie["stale_epoch"], true);

    // Next reconcile must pick healthy (penalty_tier=0) ahead of flapper (penalty_tier=1)!
    let rec2 = orch.request("orchestrator_reconcile", &json!({"now_ms": 5000})).unwrap();
    assert_eq!(rec2["admit_resolve"][0]["task_id"], "healthy");
}

#[test]
fn orchestrator_url_lease_ttl_auto_invalidates_before_cdn_dial() {
    let orch = Orchestrator::default();
    let mut t = make_task("t-ttl", "datanodes.to", "pkg1", 0);
    t.state = TaskFsmState::ReadyLeased;
    t.url_lease = Some(ResolvedUrlLease {
        direct_url: "https://tunnel5.dlproxy.uk/expired".into(),
        storage_host: "tunnel5.dlproxy.uk".into(),
        route_id: "direct".into(),
        resolved_at_ms: 1_000,
        expires_at_ms: 61_000,
        single_use: false,
        fencing_epoch: 1,
    });
    orch.request("orchestrator_sync_task", &serde_json::to_value(&t).unwrap()).unwrap();

    // At 60_000ms (only 1s left < 5s safety margin), lease auto-invalidates -> re-resolves instead of 403!
    let rec = orch.request("orchestrator_reconcile", &json!({"now_ms": 60_000})).unwrap();
    assert_eq!(rec["invalidated_urls"][0], "t-ttl");
    assert_eq!(rec["admit_download"].as_array().unwrap().len(), 0);
    assert_eq!(rec["admit_resolve"][0]["task_id"], "t-ttl");
}

#[test]
fn host_pressure_signal_opens_breaker_and_status_reports_cooldown() {
    let orch = Orchestrator::default();
    let signal = orch
        .request("orchestrator_host_signal", &json!({
            "host": "DataNodes.to", "stage": "resolve", "ok": false, "pressure": true,
            "retry_after_s": 12.0, "now_ms": 1_000_000u64,
        }))
        .unwrap();
    assert_eq!(signal["outcome"], "failure");
    assert_eq!(signal["state"], "open");
    let delay = signal["delay_ms"].as_u64().unwrap();
    assert!((12_000..=13_500).contains(&delay), "Retry-After honoured verbatim plus jitter: {delay}");

    let status = orch.request("orchestrator_host_status", &json!({ "now_ms": 1_005_000u64 })).unwrap();
    let host = &status["hosts"][0];
    assert_eq!(host["host"], "datanodes.to");
    assert_eq!(host["cooling_down"], true);
    assert_eq!(host["remaining_ms"].as_u64().unwrap(), 1_000_000 + delay - 1_005_000);

    let later = orch.request("orchestrator_host_status", &json!({ "now_ms": 1_000_000u64 + delay + 1 })).unwrap();
    assert_eq!(later["hosts"][0]["cooling_down"], false, "cooldown ends at its deadline");
}

#[test]
fn success_from_work_started_before_the_trip_does_not_close_the_breaker() {
    let orch = Orchestrator::default();
    let trip = json!({ "host": "cdn.test", "stage": "data", "ok": false, "pressure": true, "now_ms": 50_000u64 });
    let open_until = orch.request("orchestrator_host_signal", &trip).unwrap()["open_until_ms"].as_u64().unwrap();
    let early = orch
        .request("orchestrator_host_signal", &json!({ "host": "cdn.test", "stage": "data", "ok": true, "now_ms": 51_000u64 }))
        .unwrap();
    assert_eq!(early["outcome"], "ignored_while_open");
    assert_eq!(early["state"], "open");
    let after = orch
        .request("orchestrator_host_signal", &json!({ "host": "cdn.test", "stage": "data", "ok": true, "now_ms": open_until + 1 }))
        .unwrap();
    assert_eq!(after["outcome"], "recovered");
    assert_eq!(after["state"], "closed");
}

#[test]
fn non_pressure_failures_trip_only_after_the_threshold() {
    let orch = Orchestrator::default();
    let fail = |now: u64| orch
        .request("orchestrator_host_signal", &json!({ "host": "h.test", "stage": "data", "ok": false, "now_ms": now }))
        .unwrap();
    assert_eq!(fail(1_000)["state"], "closed");
    assert_eq!(fail(2_000)["state"], "closed");
    assert_eq!(fail(3_000)["state"], "open");
    assert!(orch.request("orchestrator_host_signal", &json!({ "host": "", "ok": true })).is_err());
    assert!(orch.request("orchestrator_host_signal", &json!({ "host": "h.test", "stage": "bogus" })).is_err());
}

#[test]
fn width_samples_grow_on_clean_completions_and_halve_on_throttle() {
    let orch = Orchestrator::default();
    let sample = |ok: bool, severe: bool, goodput: f64, width: u64| orch
        .request("orchestrator_host_width_sample", &json!({
            "host": "cdn.test", "ok": ok, "severe": severe, "goodput_bps": goodput,
            "active_width": width, "ceiling": 6, "ttfb_ms": 100.0,
        }))
        .unwrap();
    assert_eq!(sample(true, false, 10e6, 4)["width"], 4, "starts at 4");
    assert_eq!(sample(true, false, 10e6, 4)["width"], 5, "two clean completions earn +1");
    sample(true, false, 20e6, 5);
    assert_eq!(sample(true, false, 20e6, 5)["width"], 6);
    sample(true, false, 30e6, 6);
    assert_eq!(sample(true, false, 30e6, 6)["width"], 6, "never above the engine's ceiling");
    assert_eq!(sample(false, true, 0.0, 6)["width"], 3, "a throttle halves the width");
    let status = orch.request("orchestrator_host_status", &json!({})).unwrap();
    assert_eq!(status["hosts"][0]["data_width"], 3);
    assert!(orch.request("orchestrator_host_width_sample", &json!({ "host": "" })).is_err());
}

#[test]
fn width_does_not_grow_when_extra_streams_add_no_throughput() {
    let orch = Orchestrator::default();
    let sample = |goodput: f64, width: u64| orch
        .request("orchestrator_host_width_sample", &json!({
            "host": "flat.test", "ok": true, "goodput_bps": goodput, "active_width": width, "ceiling": 8,
        }))
        .unwrap()["width"].as_u64().unwrap();
    sample(10e6, 4);
    assert_eq!(sample(10e6, 4), 5);
    sample(10.1e6, 5);
    assert_eq!(sample(10.1e6, 5), 5, "1% more throughput from a 5th stream is not worth it");
}

#[test]
fn width_does_not_grow_when_limit_is_not_in_use() {
    let orch = Orchestrator::default();
    let sample = |goodput: f64, width: u64| orch
        .request("orchestrator_host_width_sample", &json!({
            "host": "idle.test", "ok": true, "goodput_bps": goodput, "active_width": width, "ceiling": 8,
        }))
        .unwrap()["width"].as_u64().unwrap();
    // Default limit is 4. Repeated clean completions at 1-3 streams must never inflate the limit.
    for _ in 0..4 {
        assert_eq!(sample(45e6, 1), 4);
        assert_eq!(sample(80e6, 2), 4);
        assert_eq!(sample(90e6, 3), 4);
    }
    // Reaching 4 streams with lower aggregate goodput than 3 streams (saturation) must still hold at 4.
    assert_eq!(sample(85e6, 4), 4);
    assert_eq!(sample(85e6, 4), 4);
    // Only when 4 streams deliver >6% more aggregate goodput than the 3-stream baseline does it grow to 5.
    assert_eq!(sample(110e6, 4), 5);
}

#[test]
fn pacing_spaces_link_grabs_and_widens_on_rate_limits() {
    let orch = Orchestrator::default();
    let pace = |action: &str, now: u64, extra: serde_json::Value| {
        let mut params = json!({ "host": "DataNodes.to", "action": action, "now_ms": now });
        if let (Some(p), Some(e)) = (params.as_object_mut(), extra.as_object()) {
            p.extend(e.clone());
        }
        orch.request("orchestrator_host_pace", &params).unwrap()
    };
    // Burst of 2 at the 1.2 s base interval: two grabs at once, the third waits.
    assert_eq!(pace("reserve", 10_000, json!({}))["wait_ms"], 0);
    assert_eq!(pace("reserve", 10_000, json!({}))["wait_ms"], 0);
    let wait = pace("reserve", 10_000, json!({}))["wait_ms"].as_u64().unwrap();
    assert_eq!(wait, 1_200);
    assert_eq!(pace("peek", 10_000, json!({}))["wait_ms"], 1_200, "peek changes nothing");
    assert_eq!(pace("reserve", 11_200, json!({}))["wait_ms"], 0);

    // A rate limit with Retry-After pushes the next grab at least that far out.
    let after = pace("rejection", 20_000, json!({ "kind": "rate", "retry_after_s": 10.0 }));
    assert!(after["emission_ms"].as_u64().unwrap() >= 10_000);
    assert!(after["wait_ms"].as_u64().unwrap() >= 8_000);

    // A rejected CAPTCHA answer widens more gently than a rate limit.
    let soft = Orchestrator::default();
    let gentle = soft
        .request("orchestrator_host_pace", &json!({ "host": "x.test", "action": "rejection", "kind": "challenge", "now_ms": 0 }))
        .unwrap();
    assert_eq!(gentle["emission_ms"], 1_620);

    // "record" admits regardless and reports what Rust would have required.
    let rec = Orchestrator::default();
    for _ in 0..2 {
        rec.request("orchestrator_host_pace", &json!({ "host": "r.test", "action": "record", "now_ms": 0 })).unwrap();
    }
    let third = rec.request("orchestrator_host_pace", &json!({ "host": "r.test", "action": "record", "now_ms": 0 })).unwrap();
    assert_eq!(third["wait_ms"], 1_200);
    assert!(orch.request("orchestrator_host_pace", &json!({ "host": "h.test", "action": "nope" })).is_err());
}

#[test]
fn item_width_prober_covers_backlog_flat_gain_pressure_ttl_and_breaker() {
    use super::item_prober::{CEILING_TTL_MS, COOLDOWN_STEPS_MS, ItemProbeInput, ItemWidthProber, MEASURE_WINDOW_MS, MIN_SETTLE_MS};

    let inp = |now_ms, active, waiting, bps, dead, pressure, retries, breaker, cap| ItemProbeInput {
        base_floor: 2,
        global_cap: cap,
        active_items: active,
        waiting_items: waiting,
        aggregate_goodput_bps: bps,
        dead_streams: dead,
        pressure_delta: pressure,
        retries_delta: retries,
        breaker_cap: breaker,
        now_ms,
    };

    // 1. No backlog -> stays Idle at base_floor 2.
    let mut p = ItemWidthProber::default();
    let out = p.tick(inp(1_000, 2, 0, 20.0, 0, 0, 0, None, 4));
    assert_eq!((out.width, out.state_name, out.persist), (2, "idle", false));

    // 2. Flat gain (<10%) -> reverts to 2 and enters 10m cooldown.
    assert_eq!(p.tick(inp(1_000, 2, 3, 20.0, 0, 0, 0, None, 4)).event, Some("baseline_started"));
    assert_eq!(p.tick(inp(1_000 + MIN_SETTLE_MS, 2, 3, 20.0, 0, 0, 0, None, 4)).event, None);
    let started = p.tick(inp(1_000 + MIN_SETTLE_MS + MEASURE_WINDOW_MS, 2, 3, 20.0, 0, 0, 0, None, 4));
    assert_eq!((started.event, started.width), (Some("probe_started"), 3));
    let t2 = 1_000 + MIN_SETTLE_MS + MEASURE_WINDOW_MS;
    p.tick(inp(t2 + MIN_SETTLE_MS, 3, 2, 21.0, 0, 0, 0, None, 4));
    let flat = p.tick(inp(t2 + MIN_SETTLE_MS + MEASURE_WINDOW_MS, 3, 2, 21.0, 0, 0, 0, None, 4));
    assert_eq!((flat.event, flat.width, flat.persist, flat.learned_ceiling), (Some("probe_reverted_flat"), 2, true, None));
    assert_eq!(flat.cooldown_until_ms, t2 + MIN_SETTLE_MS + MEASURE_WINDOW_MS + COOLDOWN_STEPS_MS[0]);

    // 3. >=10% gain promotes up to global_cap (never exceeding global_cap=3).
    let t3 = flat.cooldown_until_ms + 1_000;
    p.tick(inp(t3, 2, 2, 20.0, 0, 0, 0, None, 3));
    p.tick(inp(t3 + MIN_SETTLE_MS, 2, 2, 20.0, 0, 0, 0, None, 3));
    p.tick(inp(t3 + MIN_SETTLE_MS + MEASURE_WINDOW_MS, 2, 2, 20.0, 0, 0, 0, None, 3));
    let t4 = t3 + MIN_SETTLE_MS + MEASURE_WINDOW_MS;
    p.tick(inp(t4 + MIN_SETTLE_MS, 3, 1, 25.0, 0, 0, 0, None, 3));
    let promoted = p.tick(inp(t4 + MIN_SETTLE_MS + MEASURE_WINDOW_MS, 3, 1, 25.0, 0, 0, 0, None, 3));
    assert_eq!((promoted.event, promoted.width, promoted.learned_ceiling, promoted.persist), (Some("probe_promoted"), 3, Some(3), true));
    // Already at global_cap=3: stays Idle.
    assert_eq!(p.tick(inp(t4 + 40_000, 3, 2, 25.0, 0, 0, 0, None, 3)).state_name, "idle");

    // 4. Breaker supremacy clamps to 1 even with learned_ceiling=3.
    assert_eq!(p.tick(inp(t4 + 42_000, 3, 2, 25.0, 0, 0, 0, Some(1), 5)).width, 1);

    // 5. Pressure during probe aborts + escalating cooldown + demotes learned ceiling.
    let mut p2 = ItemWidthProber::default();
    p2.hydrate(Some(3), 1_000, 0, 2_000);
    p2.tick(inp(2_000, 3, 2, 30.0, 0, 0, 0, None, 5));
    p2.tick(inp(2_000 + MIN_SETTLE_MS, 3, 2, 30.0, 0, 0, 0, None, 5));
    p2.tick(inp(2_000 + MIN_SETTLE_MS + MEASURE_WINDOW_MS, 3, 2, 30.0, 0, 0, 0, None, 5));
    let aborted = p2.tick(inp(2_000 + MIN_SETTLE_MS + MEASURE_WINDOW_MS + 2_000, 4, 1, 32.0, 0, 1, 0, None, 5));
    assert_eq!((aborted.event, aborted.width, aborted.learned_ceiling, aborted.persist), (Some("probe_abort_pressure"), 2, None, true));

    // 6. Inconclusive drain aborts without cooldown.
    let mut p3 = ItemWidthProber::default();
    p3.tick(inp(1_000, 2, 2, 20.0, 0, 0, 0, None, 4));
    let drained = p3.tick(inp(3_000, 2, 0, 20.0, 0, 0, 0, None, 4));
    assert_eq!((drained.event, drained.state_name, drained.cooldown_until_ms), (Some("inconclusive_backlog_drained"), "idle", 0));

    // 7. 24h TTL decay clears learned_ceiling back to base_floor.
    let mut p4 = ItemWidthProber::default();
    p4.hydrate(Some(4), 10_000, 0, 20_000);
    assert_eq!(p4.effective_width(2, 6, None, 20_000), 4);
    assert_eq!(p4.effective_width(2, 6, None, 10_000 + CEILING_TTL_MS), 2);
    assert_eq!(p4.learned_ceiling, None);
}

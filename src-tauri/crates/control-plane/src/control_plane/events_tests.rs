use super::*;

fn capture_hub(cap: usize, window_ms: u64) -> (ControlPlaneEventHub, Arc<Mutex<Vec<(String, Value)>>>) {
    let log = Arc::new(Mutex::new(Vec::new()));
    let sink = Arc::clone(&log);
    let emitter: EventEmitter = Arc::new(move |ev, val| sink.lock().unwrap().push((ev.to_string(), val)));
    (ControlPlaneEventHub::with_config(emitter, cap, window_ms), log)
}

#[test]
fn ring_buffer_bounds_and_emits_telemetry() {
    let (hub, events) = capture_hub(3, 75);
    for i in 1..=5 {
        hub.ingest_telemetry(TelemetryEventEntry {
            id: 0, ts: "2026-12-07T00:00:00Z".into(), epoch_ms: i,
            level: if i == 5 { "ERROR".into() } else { "INFO".into() },
            subsystem: "transfer_core:download".into(), event: "PROGRESS".into(),
            task_id: Some(format!("t{i}")), context: json!({}),
        });
    }
    assert_eq!(hub.ring_len(), 3);
    let ids: Vec<u64> = hub.recent_telemetry(10).into_iter().map(|e| e.id).collect();
    assert_eq!(ids, vec![3, 4, 5]);
    assert_eq!(hub.query_telemetry(None, Some("ERROR"), Some("transfer_core:*"), 10).len(), 1);
    assert_eq!(events.lock().unwrap().len(), 5);
    assert_eq!(events.lock().unwrap()[0].0, EVENT_TELEMETRY);
}

#[test]
fn coalesces_progress_and_flushes_terminal() {
    let (hub, events) = capture_hub(10, 75);
    let t0 = Instant::now();
    let mk = |bytes, state: Option<&str>| ProgressDeltaEvent {
        task_id: "t1".into(), bytes, total: Some(1000), speed_bps: 100.0, state: state.map(String::from), ts_ms: 1,
    };
    assert!(hub.ingest_progress_at(mk(100, None), t0));
    assert!(!hub.ingest_progress_at(mk(250, None), t0 + Duration::from_millis(10)));
    assert_eq!(hub.flush_due_progress_at(t0 + Duration::from_millis(80)), 1);
    assert!(hub.ingest_progress_at(mk(1000, Some("completed")), t0 + Duration::from_millis(85)));
    let captured = events.lock().unwrap();
    assert_eq!(captured.len(), 3);
    assert_eq!(captured[0].0, EVENT_PROGRESS_DELTA);
    assert_eq!(captured[2].1["deltas"][0]["state"], "completed");
}

#[test]
fn tray_telemetry_gate_suppresses_when_hidden_and_flushes_on_restore() {
    let (hub, events) = capture_hub(10, 75);
    let t0 = Instant::now();
    let mk = |bytes| ProgressDeltaEvent {
        task_id: "t1".into(), bytes, total: Some(1000), speed_bps: 500.0, state: Some("downloading".into()), ts_ms: bytes,
    };
    assert_eq!(hub.set_ui_visible(false), 0);
    assert!(!hub.is_ui_visible());
    assert!(!hub.ingest_progress_at(mk(100), t0));
    assert!(!hub.ingest_progress_at(mk(600), t0 + Duration::from_millis(200)));
    assert_eq!(hub.flush_due_progress_at(t0 + Duration::from_millis(500)), 0);
    assert_eq!(events.lock().unwrap().len(), 0);
    assert_eq!(hub.suppressed_emissions(), 2);

    // Restoring visibility flushes only the latest coalesced delta immediately.
    assert_eq!(hub.set_ui_visible(true), 1);
    let captured = events.lock().unwrap();
    assert_eq!(captured.len(), 1);
    assert_eq!(captured[0].1["deltas"][0]["bytes"], 600);
}

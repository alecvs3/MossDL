//! Follows one transfer: progress into the list, and what became of it at the end.
use super::vpn_watch::VpnWatch;
use crate::control_plane::{
    dev_log::DevLogSink,
    disk_ledger::DiskLedger,
    events::{ControlPlaneEventHub, ProgressDeltaEvent},
    store::RustTaskStore,
};
use serde_json::{json, Value};
use std::sync::mpsc::Receiver;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

pub(super) struct Observer<'a> {
    pub store: &'a RustTaskStore,
    pub events: &'a ControlPlaneEventHub,
    pub ledger: &'a DiskLedger,
    pub log: Option<&'a DevLogSink>,
    pub id: &'a str,
    pub attempt: i64,
    pub previous: u64,
    pub vpn: Option<&'a VpnWatch>,
}

/// `again` may answer a failure, told with the bytes on disk, with the replies of a new try.
pub(super) fn observe(
    ctx: &Observer<'_>,
    mut rx: Receiver<Value>,
    again: &mut dyn FnMut(&str, u64) -> Option<Receiver<Value>>,
) -> Result<&'static str, String> {
    let Observer { store, events, ledger, log: log_sink, id, attempt, mut previous, vpn } = *ctx;
    let mut last = Instant::now();
    let started = Instant::now();
    let mut last_db_flush = Instant::now();
    let mut resumed = 0;

    loop {
        let msg = rx
            .recv()
            .unwrap_or_else(|_| json!({"error":{"message":"transfer-core disconnected"}}));
        let progress = msg["method"] == "progress";
        let payload = if progress {
            &msg["params"]
        } else {
            &msg["result"]
        };
        let bytes = payload["bytes"].as_u64();
        let state = if progress {
            "downloading"
        } else if bytes.is_some() {
            "completed"
        } else {
            match msg["error"]["code"].as_str() {
                Some("PAUSED") => "paused",
                Some("CANCELED") => "canceled",
                _ => "failed",
            }
        };
        if state == "failed" {
            let error = msg["error"]["message"].as_str().unwrap_or_default();
            if let Some(replies) = vpn.and_then(|vpn| vpn.resume(error, resumed)) {
                (rx, last, resumed) = (replies, Instant::now(), resumed + 1);
                continue;
            }
            if let Some(replies) = again(error, previous) {
                (rx, last) = (replies, Instant::now());
                continue;
            }
        }
        let total = if state == "completed" {
            bytes
        } else {
            payload["total"].as_u64()
        };
        let elapsed = last.elapsed();
        if progress && elapsed < Duration::from_millis(100) {
            continue;
        }
        let speed = if progress {
            bytes.unwrap_or(0).saturating_sub(previous) as f64 / elapsed.as_secs_f64()
        } else {
            0.
        };
        previous = bytes.unwrap_or(previous);
        last = Instant::now();
        let error = if state == "failed" {
            msg["error"]["message"].as_str()
        } else {
            None
        };
        if !progress || last_db_flush.elapsed() >= Duration::from_secs(1) {
            let mut saved = store.update_direct(id, attempt, state, bytes, total, speed, error);
            // A busy database must not leave a finished download showing as active.
            for _ in 0..3 {
                if progress || !saved.as_ref().is_err_and(|e| e.contains("locked") || e.contains("busy")) {
                    break;
                }
                std::thread::sleep(Duration::from_secs(1));
                saved = store.update_direct(id, attempt, state, bytes, total, speed, error);
            }
            match saved {
                Err(e) if progress && (e.contains("locked") || e.contains("busy")) => {
                    eprintln!("[DIRECT_TRANSFER_PROGRESS_SKIPPED] task={id} {e}");
                    store.record_live_progress(id, attempt, bytes, total, speed);
                }
                other => other?,
            }
            last_db_flush = Instant::now();
        } else {
            store.record_live_progress(id, attempt, bytes, total, speed);
        }
        if let Some(size) = total {
            ledger.update_written(id, size, previous)
        }
        events.ingest_progress(ProgressDeltaEvent {
            task_id: id.into(),
            bytes: previous,
            total,
            speed_bps: speed,
            state: Some(state.into()),
            ts_ms: SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap_or_default()
                .as_millis() as u64,
        });
        if !progress {
            if let Some(sink) = log_sink {
                let dur_ms = started.elapsed().as_secs_f64() * 1000.0;
                let lvl = if state == "failed" { "ERROR" } else { "INFO" };
                sink.record(
                    lvl,
                    "control_plane",
                    "direct:transfer",
                    &format!("rust-direct task transitioned to '{state}'"),
                    None,
                    Some(id.to_string()),
                    Some(dur_ms),
                    Some(json!({ "state": state, "bytes": previous, "total": total })),
                    error.map(|m| json!({ "type": "DirectTransferError", "message": m })),
                );
            }
            return Ok(state);
        }
    }
}

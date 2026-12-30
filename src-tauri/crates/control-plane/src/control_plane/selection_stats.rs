//! Pure-Rust Multi-Selection Aggregate Inspector metrics.
//! Computes combined size, combined speed, longest ETA, status breakdown,
//! and non-resumable pause risk across a committed selection of task IDs.

use serde::{Deserialize, Serialize};
use serde_json::Value;

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SelectionAggregate {
    pub count: usize,
    pub active_count: usize,
    pub paused_count: usize,
    pub completed_count: usize,
    pub failed_count: usize,
    pub queued_count: usize,
    pub needs_user_count: usize,
    pub total_bytes: u64,
    pub downloaded_bytes: u64,
    pub remaining_bytes: u64,
    pub progress_percent: f64,
    pub combined_speed_bps: f64,
    pub longest_eta_seconds: Option<f64>,
    pub non_resumable_active_count: usize,
    pub non_resumable_at_risk_bytes: u64,
}

fn is_active_state(state: &str) -> bool {
    matches!(state, "downloading" | "resolving" | "preflight" | "verifying" | "postprocessing" | "retrying")
}

/// Aggregate metrics across a slice of serialized task JSON objects (from `RustTaskStore::list_tasks`).
pub fn aggregate_tasks(tasks: &[Value]) -> SelectionAggregate {
    let mut agg = SelectionAggregate {
        count: tasks.len(),
        active_count: 0,
        paused_count: 0,
        completed_count: 0,
        failed_count: 0,
        queued_count: 0,
        needs_user_count: 0,
        total_bytes: 0,
        downloaded_bytes: 0,
        remaining_bytes: 0,
        progress_percent: 0.0,
        combined_speed_bps: 0.0,
        longest_eta_seconds: None,
        non_resumable_active_count: 0,
        non_resumable_at_risk_bytes: 0,
    };

    let mut max_eta: Option<f64> = None;

    for task in tasks {
        let state = task.get("state").and_then(Value::as_str).unwrap_or("");
        match state {
            "completed" => agg.completed_count += 1,
            "paused" => agg.paused_count += 1,
            "failed" | "canceled" => agg.failed_count += 1,
            "queued" => agg.queued_count += 1,
            "needs_user" => agg.needs_user_count += 1,
            s if is_active_state(s) => agg.active_count += 1,
            _ => {}
        }

        let size = task.get("size").and_then(Value::as_u64).unwrap_or(0);
        let done_raw = task.get("completed_bytes").and_then(Value::as_u64).unwrap_or(0);
        let done = if size > 0 { done_raw.min(size) } else { done_raw };

        agg.total_bytes = agg.total_bytes.saturating_add(size);
        agg.downloaded_bytes = agg.downloaded_bytes.saturating_add(done);
        let rem = size.saturating_sub(done);
        agg.remaining_bytes = agg.remaining_bytes.saturating_add(rem);

        if state == "downloading" {
            let speed = task
                .get("speed_bytes_per_second")
                .and_then(Value::as_f64)
                .filter(|v| v.is_finite() && *v > 0.0)
                .unwrap_or(0.0);
            agg.combined_speed_bps += speed;

            let task_eta = task
                .get("eta_seconds")
                .and_then(Value::as_f64)
                .filter(|v| v.is_finite() && *v >= 0.0)
                .or_else(|| {
                    if speed > 0.0 && rem > 0 {
                        Some(rem as f64 / speed)
                    } else {
                        None
                    }
                });
            if let Some(eta) = task_eta {
                max_eta = Some(match max_eta {
                    Some(cur) => cur.max(eta),
                    None => eta,
                });
            }

            let accept_ranges = task.get("accept_ranges").and_then(Value::as_bool);
            if accept_ranges == Some(false) && done > 0 {
                agg.non_resumable_active_count += 1;
                agg.non_resumable_at_risk_bytes = agg.non_resumable_at_risk_bytes.saturating_add(done);
            }
        }
    }

    if agg.total_bytes > 0 {
        agg.progress_percent = ((agg.downloaded_bytes as f64 / agg.total_bytes as f64) * 100.0).clamp(0.0, 100.0);
    } else if agg.count > 0 && agg.completed_count == agg.count {
        agg.progress_percent = 100.0;
    }
    agg.longest_eta_seconds = max_eta;
    agg
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn computes_combined_size_speed_longest_eta_and_non_resumable_risk() {
        let tasks = vec![
            json!({
                "id": "t1",
                "state": "downloading",
                "size": 1_000_000_000u64,
                "completed_bytes": 400_000_000u64,
                "speed_bytes_per_second": 20_000_000.0,
                "eta_seconds": 30.0,
                "accept_ranges": false
            }),
            json!({
                "id": "t2",
                "state": "downloading",
                "size": 2_000_000_000u64,
                "completed_bytes": 500_000_000u64,
                "speed_bytes_per_second": 10_000_000.0,
                "eta_seconds": 150.0,
                "accept_ranges": true
            }),
            json!({
                "id": "t3",
                "state": "paused",
                "size": 500_000_000u64,
                "completed_bytes": 100_000_000u64,
                "speed_bytes_per_second": 0.0
            }),
        ];

        let agg = aggregate_tasks(&tasks);
        assert_eq!(agg.count, 3);
        assert_eq!(agg.active_count, 2);
        assert_eq!(agg.paused_count, 1);
        assert_eq!(agg.total_bytes, 3_500_000_000);
        assert_eq!(agg.downloaded_bytes, 1_000_000_000);
        assert_eq!(agg.remaining_bytes, 2_500_000_000);
        assert!((agg.combined_speed_bps - 30_000_000.0).abs() < 1e-6);
        assert_eq!(agg.longest_eta_seconds, Some(150.0));
        assert_eq!(agg.non_resumable_active_count, 1);
        assert_eq!(agg.non_resumable_at_risk_bytes, 400_000_000);
    }

    #[test]
    fn falls_back_to_remaining_over_speed_when_eta_missing() {
        let tasks = vec![json!({
            "id": "t1",
            "state": "downloading",
            "size": 1000u64,
            "completed_bytes": 200u64,
            "speed_bytes_per_second": 100.0
        })];
        let agg = aggregate_tasks(&tasks);
        assert_eq!(agg.longest_eta_seconds, Some(8.0));
    }
}

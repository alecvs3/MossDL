//! Incremental engine event reducer mirroring `src/lib/engineEvents.ts`.
//!
//! Enforces monotonic revision guards so out-of-order async packets from
//! multi-threaded Rust channels can NEVER rewind progress or resurrect states.

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::downloads::DownloadItem;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct EngineEvent {
    pub id: i64,
    pub event_type: String,
    pub task_id: Option<String>,
    pub payload: Value,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ArchiveChoice {
    pub task_id: String,
    pub input_path: String,
    pub output_directory: String,
    pub expected_size: u64,
    pub package_key: String,
}

fn archive_event_stage(event_type: &str) -> Option<&'static str> {
    match event_type {
        "ArchiveQueued" => Some("unraring_pending"),
        "ArchiveStarted" => Some("unraring_extracting"),
        "ArchiveVerifying" => Some("verifying_integrity"),
        "ArchiveCleanupPending" | "ArchiveCompleted" => Some("archive_cleanup"),
        "ArchiveFailed" => Some("archive_failed"),
        "ArchiveNeedsUser" => Some("archive_needs_user"),
        "ArchiveCanceled" => Some("completed"),
        _ => None,
    }
}

fn stage_rank(stage: Option<&str>) -> u8 {
    match stage.unwrap_or("") {
        "resolving_metadata" => 1,
        "hoster_wait_timer" => 2,
        "captcha_challenge_detected" => 3,
        "captcha_solving" => 4,
        "captcha_verifying" => 5,
        "direct_link_acquired" => 6,
        "downloading" => 7,
        "verifying_integrity" => 8,
        "unraring_pending" => 9,
        "unraring_extracting" => 10,
        "archive_cleanup" => 11,
        "completed" => 12,
        "archive_failed" | "archive_needs_user" => 13,
        _ => 0,
    }
}

/// Apply one engine event to `task` if and only if its revision is monotonic.
/// Returns `true` if `task` was mutated, `false` if rejected as stale/no-op.
pub fn apply_task_event(task: &mut DownloadItem, event: &EngineEvent) -> bool {
    let Some(obj) = event.payload.as_object() else {
        return false;
    };

    // Guardrail: reject stale/out-of-order revisions!
    if let Some(rev) = obj.get("revision").and_then(Value::as_i64) {
        if rev < task.revision {
            return false;
        }
        task.revision = rev;
    }

    let mut changed = false;
    if let Some(state) = obj.get("state").and_then(Value::as_str) {
        if task.state != state {
            task.state = state.to_string();
            changed = true;
        }
    }
    if let Some(done) = obj.get("completed_bytes").and_then(Value::as_u64) {
        if task.completed_bytes != done {
            task.completed_bytes = done;
            changed = true;
        }
    }
    if let Some(size) = obj.get("size").and_then(Value::as_u64) {
        if task.size != size {
            task.size = size;
            changed = true;
        }
    }
    if let Some(speed) = obj.get("speed_bytes_per_second").and_then(Value::as_f64) {
        task.speed_bps = speed;
        changed = true;
    }
    if let Some(err) = obj.get("error") {
        let next_err = err.as_str().map(str::to_string);
        if task.error != next_err {
            task.error = next_err;
            changed = true;
        }
    }

    if let Some(target_stage) = archive_event_stage(&event.event_type) {
        let cur = task.stage.as_deref();
        let cur_stopped = matches!(cur, Some("archive_failed" | "archive_needs_user"));
        let can_advance = cur_stopped || stage_rank(Some(target_stage)) >= stage_rank(cur).max(7);
        if can_advance && cur != Some(target_stage) {
            task.stage = Some(target_stage.to_string());
            changed = true;
        }
    } else if let Some(stage) = obj.get("stage").and_then(Value::as_str) {
        if task.stage.as_deref() != Some(stage) {
            task.stage = Some(stage.to_string());
            changed = true;
        }
    }

    changed
}

pub fn extract_archive_choices(events: &[EngineEvent]) -> Vec<ArchiveChoice> {
    let mut out = Vec::new();
    for ev in events {
        if ev.event_type != "ArchiveChoiceRequired" {
            continue;
        }
        let Some(obj) = ev.payload.as_object() else { continue };
        let task_id = obj
            .get("task_id")
            .and_then(Value::as_str)
            .or(ev.task_id.as_deref());
        let input_path = obj.get("input_path").and_then(Value::as_str);
        if let (Some(tid), Some(inp)) = (task_id, input_path) {
            out.push(ArchiveChoice {
                task_id: tid.to_string(),
                input_path: inp.to_string(),
                output_directory: obj.get("output_directory").and_then(Value::as_str).unwrap_or("").to_string(),
                expected_size: obj.get("expected_size").and_then(Value::as_u64).unwrap_or(0),
                package_key: obj.get("package_key").and_then(Value::as_str).unwrap_or(tid).to_string(),
            });
        }
    }
    out
}

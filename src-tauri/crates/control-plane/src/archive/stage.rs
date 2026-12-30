//! Shows what an extraction does in its download's row, as `apply_archive_stage` in `engine/archive_service.py`.

use crate::control_plane::store::RustTaskStore;
use crate::wave2::lifecycle::is_legal_transition;
use rusqlite::{params, OptionalExtension};
use serde_json::{json, Value};

const MAX_HISTORY: usize = 50;

fn stage_of(event: &str) -> Option<&'static str> {
    Some(match event {
        "ArchiveQueued" => "unraring_pending",
        "ArchiveStarted" => "unraring_extracting",
        "ArchiveCompleted" => "completed",
        "ArchiveFailed" => "archive_failed",
        "ArchiveNeedsUser" => "archive_needs_user",
        // The parts are still downloaded; only the extraction stopped.
        "ArchiveCanceled" => "completed",
        _ => return None,
    })
}

/// `job` is the row of the extraction, `more` what the row does not say. Nothing happens without a download.
pub(super) fn show(store: &RustTaskStore, event: &str, job: &Value, more: Value) -> Result<(), String> {
    let (Some(stage), Some(task)) = (stage_of(event), job["task_id"].as_str().filter(|id| !id.is_empty())) else { return Ok(()) };
    let mut detail = json!({ "source": "archive", "event": event, "job_id": job["id"] });
    for key in ["operation", "state", "progress_bytes", "expected_size", "observed_size", "error", "output_directory", "recovery_reason"] {
        if !job[key].is_null() {
            detail[key] = job[key].clone();
        }
    }
    if let (Some(detail), Value::Object(more)) = (detail.as_object_mut(), more) {
        detail.extend(more);
    }
    let now = crate::control_plane::wave4_rpc::now_secs();
    let changed = store.with_conn(|conn| {
        let row: Option<(Option<String>, Option<String>)> = conn
            .query_row("SELECT stage, stage_history_json FROM tasks WHERE id=?1", [task], |r| Ok((r.get(0)?, r.get(1)?)))
            .optional().map_err(|e| e.to_string())?;
        let Some((before, history)) = row else { return Ok(false) };
        let mut history: Vec<Value> = history.and_then(|raw| serde_json::from_str(&raw).ok()).unwrap_or_default();
        if before.as_deref() != Some(stage) {
            history.push(json!({ "from": before, "to": stage, "entered_at": now, "forced": !is_legal_transition(before.as_deref(), stage),
                                 "source": format!("archive:{event}"), "detail": detail }));
            history.drain(..history.len().saturating_sub(MAX_HISTORY));
        }
        let fail = |e: rusqlite::Error| e.to_string();
        let tx = conn.unchecked_transaction().map_err(fail)?;
        tx.execute("UPDATE tasks SET stage=?2, stage_detail_json=?3, stage_history_json=?4, revision=revision+1, updated_at=?5,
                           stage_entered_at=CASE WHEN stage IS ?2 THEN stage_entered_at ELSE ?5 END WHERE id=?1",
            params![task, stage, detail.to_string(), json!(history).to_string(), now]).map_err(fail)?;
        let event = json!({ "stage": stage, "previous_stage": before, "stage_detail": detail, "stage_entered_at": now });
        tx.execute("INSERT INTO event_outbox(event_type,task_id,payload_json,created_at) VALUES ('TaskStageChanged',?1,?2,?3)",
            params![task, event.to_string(), now]).map_err(fail)?;
        tx.commit().map_err(fail)?;
        Ok(true)
    })?;
    if changed {
        store.bump_tasks_rev();
    }
    Ok(())
}

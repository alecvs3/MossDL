//! Headless Rust `UiTestBridge` binary (`mossdl-ui-model-bridge`).
//!
//! Speaks newline-delimited JSON-RPC 2.0 on stdin/stdout (matching
//! `rust_migration/parity/drivers/rust_ipc_driver.py`) against the real
//! SQLite v8 database (`<data_dir>/downloads.sqlite3`). Future GPUI / egui /
//! Blitz spikes embed this exact bridge alongside their renderer.

use std::io::{self, BufRead, Write};
use std::path::PathBuf;
use std::time::{SystemTime, UNIX_EPOCH};

use mossdl_ui_model::bridge_protocol::{dispatch_model_command, BridgeRequest, BridgeResponse};
use mossdl_ui_model::downloads::{can_perform_transfer_action, DownloadItem, TransferAction};
use mossdl_ui_model::shell::AppUiModel;
use rusqlite::{params, Connection};
use serde_json::{json, Value};

fn parse_data_dir() -> PathBuf {
    let args: Vec<String> = std::env::args().collect();
    for i in 0..args.len() {
        if args[i] == "--data-dir" && i + 1 < args.len() {
            return PathBuf::from(&args[i + 1]);
        }
    }
    PathBuf::from(".")
}

fn open_db(data_dir: &PathBuf) -> Option<Connection> {
    let path = data_dir.join("downloads.sqlite3");
    let conn = Connection::open(path).ok()?;
    let _ = conn.busy_timeout(std::time::Duration::from_secs(3));
    Some(conn)
}

fn sync_from_db(model: &mut AppUiModel, data_dir: &PathBuf) {
    let Some(conn) = open_db(data_dir) else { return };
    let mut stmt = match conn.prepare(
        "SELECT id, COALESCE(display_name, ''), source_url, destination, state,
                COALESCE(size, 0), COALESCE(completed_bytes, 0),
                COALESCE(speed_bytes_per_second, 0.0), COALESCE(revision, 1),
                stage, error, package_key, package_part_number, package_part_count
         FROM tasks ORDER BY queue_id, priority DESC, queue_order, created_at, rowid",
    ) {
        Ok(s) => s,
        Err(_) => return,
    };
    let rows = stmt.query_map([], |r| {
        Ok(DownloadItem {
            id: r.get(0)?,
            name: r.get(1)?,
            url: r.get(2)?,
            destination: r.get(3)?,
            state: r.get(4)?,
            size: r.get::<_, i64>(5)?.max(0) as u64,
            completed_bytes: r.get::<_, i64>(6)?.max(0) as u64,
            speed_bps: r.get(7)?,
            revision: r.get(8)?,
            stage: r.get(9)?,
            error: r.get(10)?,
            package_key: r.get(11)?,
            package_part_number: r.get(12)?,
            package_part_count: r.get(13)?,
            package_name: None,
            ..Default::default()
        })
    });
    if let Ok(iter) = rows {
        let items: Vec<DownloadItem> = iter.filter_map(Result::ok).collect();
        model.set_downloads(items);
    }
    if let Ok(hist_cnt) = conn.query_row::<i64, _, _>(
        "SELECT COUNT(*) FROM tasks WHERE state IN ('completed', 'failed', 'canceled')",
        [],
        |r| r.get(0),
    ) {
        model.history_count = hist_cnt.max(0) as usize;
    }
}

fn now_secs() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs() as f64)
        .unwrap_or(0.0)
}

fn apply_toolbar_db(model: &mut AppUiModel, data_dir: &PathBuf, variant: &str) -> Result<Value, String> {
    if variant == "add-url" {
        model.open_modal("Add URL");
        return Ok(json!({ "opened": "Add URL" }));
    }
    if variant == "delete" {
        model.open_modal("Delete downloads");
        return Ok(json!({ "opened": "Delete downloads" }));
    }
    if variant == "clear" {
        model.open_modal("Clear completed");
        return Ok(json!({ "opened": "Clear completed" }));
    }

    let Some(conn) = open_db(data_dir) else {
        return Err("SQLite DB unavailable".into());
    };
    let all_ids: Vec<String> = model.downloads.iter().map(|d| d.id.clone()).collect();
    let target_ids = model.selection.resolve_target_ids(&all_ids);
    let scope: Vec<&DownloadItem> = if target_ids.is_empty() {
        model.downloads.iter().collect()
    } else {
        model.downloads.iter().filter(|d| target_ids.contains(&d.id)).collect()
    };

    let action = match variant {
        "pause" => Some((TransferAction::Pause, "paused")),
        "resume" => Some((TransferAction::Resume, "downloading")),
        "stop" => Some((TransferAction::Stop, "canceled")),
        "retry" => Some((TransferAction::Restart, "queued")),
        _ => None,
    };
    if let Some((act, next_state)) = action {
        for item in scope {
            if can_perform_transfer_action(item.normalized_status(), act) {
                let _ = conn.execute(
                    "UPDATE tasks SET state = ?, error = NULL, revision = revision + 1, updated_at = ? WHERE id = ?",
                    params![next_state, now_secs(), item.id],
                );
            }
        }
        sync_from_db(model, data_dir);
    }
    Ok(json!({ "ok": true }))
}

fn confirm_modal_action(model: &mut AppUiModel, data_dir: &PathBuf, text_regex: &str) -> Result<Value, String> {
    let top = model.modal_stack.pop().unwrap_or_default();
    let lower = text_regex.to_lowercase();
    if let Some(conn) = open_db(data_dir) {
        if top == "Clear completed" && (lower.contains("clear") || lower.contains("confirm")) {
            let _ = conn.execute("DELETE FROM tasks WHERE state = 'completed'", []);
        } else if top == "Delete downloads" && (lower.contains("delete") || lower.contains("remove")) {
            let all_ids: Vec<String> = model.downloads.iter().map(|d| d.id.clone()).collect();
            for tid in model.selection.resolve_target_ids(&all_ids) {
                let _ = conn.execute("DELETE FROM tasks WHERE id = ?", params![tid]);
            }
        }
    }
    sync_from_db(model, data_dir);
    Ok(json!({ "confirmed": top }))
}

fn submit_add_url_db(model: &mut AppUiModel, data_dir: &PathBuf, url: &str) -> Result<Value, String> {
    let _ = model.modal_stack.pop();
    let leaf = url.trim_end_matches('/').rsplit('/').next().unwrap_or("download.bin");
    let dest = data_dir.join("downloads").join(leaf);
    let now = now_secs();
    let id = format!("t-rs-{:x}", (now * 1_000_000.0) as u64);
    if let Some(conn) = open_db(data_dir) {
        conn.execute(
            "INSERT INTO tasks (id, source_url, destination, display_name, provider, state, size, completed_bytes, retry_count, revision, category, stage, stage_detail_json, stage_entered_at, created_at, updated_at, queue_id, priority, queue_order)
             VALUES (?1, ?2, ?3, ?4, 'direct', 'downloading', 1048576, 0, 0, 1, 'archives', 'downloading', '{}', ?5, ?5, ?5, 'default', 0, 0)",
            params![id, url, dest.to_string_lossy().to_string(), leaf, now],
        )
        .map_err(|e| e.to_string())?;
    }
    sync_from_db(model, data_dir);
    Ok(json!({ "id": id, "name": leaf }))
}

fn main() {
    let data_dir = parse_data_dir();
    let mut model = AppUiModel::default();
    sync_from_db(&mut model, &data_dir);

    let stdin = io::stdin();
    let mut stdout = io::stdout();
    for line in stdin.lock().lines() {
        let Ok(line) = line else { break };
        if line.trim().is_empty() {
            continue;
        }
        let req: BridgeRequest = match serde_json::from_str(&line) {
            Ok(r) => r,
            Err(e) => {
                let resp = BridgeResponse::err(Value::Null, format!("Invalid JSON-RPC: {e}"));
                let _ = writeln!(stdout, "{}", serde_json::to_string(&resp).unwrap());
                let _ = stdout.flush();
                continue;
            }
        };

        let is_shutdown = req.method == "shutdown";
        let result = match req.method.as_str() {
            "force_refresh" => {
                sync_from_db(&mut model, &data_dir);
                Ok(json!({ "ok": true }))
            }
            "click_toolbar" => {
                let variant = req.params.get("variant").and_then(Value::as_str).unwrap_or("");
                apply_toolbar_db(&mut model, &data_dir, variant)
            }
            "click_button_text" => {
                let pat = req.params.get("text_regex").and_then(Value::as_str).unwrap_or("");
                confirm_modal_action(&mut model, &data_dir, pat)
            }
            "submit_add_url" => {
                let url = req.params.get("url").and_then(Value::as_str).unwrap_or("");
                submit_add_url_db(&mut model, &data_dir, url)
            }
            _ => dispatch_model_command(&mut model, &req.method, &req.params),
        };

        let resp = match result {
            Ok(v) => BridgeResponse::ok(req.id, v),
            Err(e) => BridgeResponse::err(req.id, e),
        };
        let _ = writeln!(stdout, "{}", serde_json::to_string(&resp).unwrap());
        let _ = stdout.flush();
        if is_shutdown {
            break;
        }
    }
}

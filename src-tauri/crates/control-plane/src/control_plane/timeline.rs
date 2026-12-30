//! Everything recorded about one download, in order, as `engine/activity_history.py::build_task_timeline` tells it.

use super::store::RustTaskStore;
use super::wave3_rpc::captcha_entry;
use crate::wave2::lifecycle::stage_label;
use serde_json::{json, Value};

/// A stage before the transfer held longer than this is reported as a stall.
const STALL_SECONDS: f64 = 45.0;
const STALL_EXEMPT: &[&str] = &["downloading", "verifying_integrity", "unraring_extracting", "archive_cleanup", "hoster_wait_timer", "completed", "failed"];

fn text<'a>(row: &'a Value, key: &str) -> Option<&'a str> {
    row[key].as_str().filter(|s| !s.is_empty())
}

fn seconds(row: &Value, key: &str) -> f64 {
    row[key].as_f64().unwrap_or(0.0)
}

pub fn task_timeline(store: &RustTaskStore, id: &str, now: f64) -> Result<Value, String> {
    let Some(task) = store.get_task(id)? else {
        // Removed from the list: History still knows when it ran and how it ended.
        let record = store.list_history(50_000)?.into_iter().find(|r| r["id"] == id).ok_or("task not found")?;
        return Ok(build(&record, now, removed_events(&record), 0));
    };
    let rows = |sql: &str| store.rows(sql, id);
    let mut events = stage_events(&task, now);
    for row in rows("SELECT * FROM captcha_challenges WHERE task_id=?1 ORDER BY created_at DESC")? {
        let entry = captcha_entry(&row, now);
        let outcome = entry["outcome"].as_str().unwrap_or("pending");
        let verb = if outcome == "pending" { "waiting" } else { outcome };
        let by = entry["solver_label"].as_str().filter(|_| verb == "solved").map(|s| format!(" by {s}")).unwrap_or_default();
        events.push(json!({
            "at": seconds(&entry, "created_at"), "kind": "captcha",
            "title": format!("{} {verb}{by}", entry["type_label"].as_str().unwrap_or("Captcha")),
            "tone": match outcome { "solved" => "success", "failed" => "error", "stalled" => "warning", _ => "neutral" },
            "duration_seconds": entry["duration_seconds"], "detail": entry["error"], "captcha": entry,
        }));
    }
    let hops = rows("SELECT * FROM shortlink_chains WHERE task_id=?1 ORDER BY hop")?;
    for hop in &hops {
        let failed = text(hop, "error").is_some() || hop["state"] == "failed";
        events.push(json!({
            "at": seconds(hop, "updated_at"), "kind": "shortlink",
            "title": format!("Shortlink step {}: {}", hop["hop"].as_i64().unwrap_or(0) + 1, text(hop, "host").unwrap_or("unknown host")),
            "tone": if failed { "error" } else { "neutral" },
            "detail": text(hop, "error").or(hop["state"].as_str()),
            "hop": { "hop": hop["hop"], "host": hop["host"], "state": hop["state"], "provider": hop["provider"] },
        }));
    }
    for row in rows("SELECT * FROM provider_attempts WHERE task_id=?1")? {
        let outcome = row["outcome"].as_str().unwrap_or("");
        let (started, ended) = (seconds(&row, "started_at"), seconds(&row, "ended_at"));
        events.push(json!({
            "at": started, "kind": "provider",
            "title": format!("{}: {}", text(&row, "provider_id").unwrap_or("Provider"),
                if outcome.is_empty() { "attempted".into() } else { outcome.replace('_', " ") }),
            "tone": match outcome {
                "resolved" | "completed" | "success" => "success",
                "failed" => "error",
                _ if text(&row, "error").is_some() => "warning",
                _ => "neutral",
            },
            "duration_seconds": (started != 0.0 && ended != 0.0).then_some(ended - started),
            "detail": text(&row, "error").map(String::from)
                .or_else(|| row["status_code"].as_i64().filter(|c| *c != 0).map(|c| format!("HTTP {c}"))),
        }));
    }
    let mut changes = rows("SELECT * FROM task_transitions WHERE task_id=?1 ORDER BY id DESC LIMIT 500")?;
    changes.sort_by(|a, b| seconds(a, "created_at").total_cmp(&seconds(b, "created_at")));
    let mut previous = None;
    for row in &changes {
        let key = (row["to_state"].clone(), row["reason"].clone());
        let repeated = previous.as_ref() == Some(&key);
        previous = Some(key);
        let Some(title) = state_title(row["to_state"].as_str().unwrap_or("")).filter(|_| !repeated) else { continue };
        events.push(state_event(seconds(row, "created_at"), title, &row["reason"]));
    }
    for row in rows("SELECT * FROM diagnostic_logs WHERE task_id=?1 ORDER BY id DESC LIMIT 500")? {
        let level = row["level"].as_str().unwrap_or("").to_lowercase();
        let internal = matches!(row["stage"].as_str(), Some("state" | "lifecycle"));
        if internal || !matches!(level.as_str(), "warn" | "warning" | "error" | "fatal") {
            continue;
        }
        events.push(json!({
            "at": seconds(&row, "created_at"), "kind": "log",
            "title": row["message"].as_str().unwrap_or("").chars().take(240).collect::<String>(),
            "tone": if matches!(level.as_str(), "error" | "fatal") { "error" } else { "warning" },
            "detail": row["stage"],
        }));
    }
    Ok(build(&task, now, events, hops.len()))
}

fn state_title(state: &str) -> Option<&'static str> {
    Some(match state {
        "paused" => "Paused",
        "failed" => "Failed",
        "canceled" => "Cancelled",
        "retrying" => "Retrying",
        _ => return None,
    })
}

fn state_event(at: f64, title: &str, detail: &Value) -> Value {
    json!({ "at": at, "kind": "state", "title": title, "detail": detail,
        "tone": match title { "Failed" => "error", "Retrying" => "warning", _ => "neutral" } })
}

fn removed_events(record: &Value) -> Vec<Value> {
    let (started, finished) = (seconds(record, "started_at"), seconds(record, "finished_at"));
    let stage = |at: f64, name: &str, held: f64, tone: &str| json!({
        "at": at, "kind": "stage", "title": stage_label(Some(name)), "stage": name,
        "duration_seconds": held, "stalled": false, "tone": tone, "detail": null,
    });
    let mut events = Vec::new();
    if started > 0.0 {
        events.push(stage(started, "downloading", (finished - started).max(0.0), "neutral"));
    }
    if finished > 0.0 {
        let state = record["state"].as_str().unwrap_or("");
        match state_title(state) {
            Some(title) => events.push(state_event(finished, title, &record["error"])),
            None if state == "completed" => events.push(stage(finished, "completed", 0.0, "success")),
            None => {}
        }
    }
    events
}

fn stage_events(task: &Value, now: f64) -> Vec<Value> {
    let end = task["finished_at"].as_f64().filter(|t| *t != 0.0).unwrap_or(now);
    let history = task["stage_history"].as_array().map(Vec::as_slice).unwrap_or(&[]);
    let mut events = Vec::new();
    for (index, entry) in history.iter().enumerate() {
        // A failure is told by its change of state, which has the reason.
        let (Some(stage), Some(entered)) = (text(entry, "to").filter(|s| *s != "failed"), entry["entered_at"].as_f64()) else { continue };
        let left = history[index + 1..].iter().find_map(|e| e["entered_at"].as_f64()).unwrap_or(end);
        let held = (left - entered).max(0.0);
        let stalled = !STALL_EXEMPT.contains(&stage) && held >= STALL_SECONDS;
        events.push(json!({
            "at": entered, "kind": "stage", "title": stage_label(Some(stage)), "stage": stage,
            "duration_seconds": held, "stalled": stalled,
            "tone": if stage == "completed" { "success" } else if stalled { "warning" } else { "neutral" },
            "detail": text(&entry["detail"], "manual_reason").or(entry["detail"]["reason"].as_str()),
        }));
    }
    events
}

fn build(task: &Value, now: f64, mut events: Vec<Value>, hops: usize) -> Value {
    let end = task["finished_at"].as_f64().filter(|t| *t != 0.0).unwrap_or(now);
    events.sort_by(|a, b| seconds(a, "at").total_cmp(&seconds(b, "at")));
    let started = events.first().map(|e| seconds(e, "at"));
    let outcome = |wanted: &[&str]| events.iter().filter(|e| e["kind"] == "captcha")
        .filter(|e| wanted.is_empty() || e["captcha"]["outcome"].as_str().is_some_and(|o| wanted.contains(&o))).count();
    let mut longest: Option<&Value> = None;
    for event in events.iter().filter(|e| e["stalled"] == true) {
        if longest.is_none_or(|l| seconds(event, "duration_seconds") > seconds(l, "duration_seconds")) {
            longest = Some(event);
        }
    }
    json!({
        "task_id": task["id"], "state": task["state"], "error": task["error"],
        "started_at": started, "finished_at": task["finished_at"],
        "duration_seconds": started.filter(|s| *s != 0.0).map(|s| end - s),
        "captchas": { "total": outcome(&[]), "solved": outcome(&["solved"]), "failed": outcome(&["failed", "stalled"]) },
        "shortlink_hops": hops,
        "stalled_at": longest.map(|e| e["title"].clone()),
        "events": events,
    })
}

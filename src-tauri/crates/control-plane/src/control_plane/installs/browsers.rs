//! Node, Clearcote and Camoufox in one go, two at a time, each with its own progress and error.

use super::{lock, log, remove, Kind, Site};
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};

const AT_ONCE: usize = 2;

pub(super) struct Batch {
    running: bool,
    cleaned: bool,
    items: [Value; 3],
}

impl Default for Batch {
    fn default() -> Self {
        Self { running: false, cleaned: false, items: std::array::from_fn(|_| item(false, Value::Null)) }
    }
}

fn item(installed: bool, status: Value) -> Value {
    json!({
        "running": false, "installed": installed, "percent": if installed { 100 } else { 0 },
        "message": if installed { "Installed" } else { "" }, "error": null, "status": status,
    })
}

pub(super) fn shown(batch: &Batch, sandbox: Option<&Path>) -> Value {
    let percent: i64 = batch.items.iter().filter_map(|item| item["percent"].as_i64()).sum();
    let items: serde_json::Map<String, Value> = Kind::ALL.iter().zip(&batch.items).map(|(kind, item)| (kind.name().to_owned(), item.clone())).collect();
    json!({
        "running": batch.running, "overall_percent": (percent as f64 / 3.0).round() as i64, "sandbox_active": sandbox.is_some(),
        "sandbox_dir": sandbox, "sandbox_cleaned": batch.cleaned, "items": items,
    })
}

pub(super) fn start(shared: &Arc<Mutex<Batch>>, site: Site, targets: &Value, sandbox: Option<PathBuf>) -> Value {
    let named: Vec<Kind> = Kind::ALL.into_iter().filter(|kind| targets.as_array().is_some_and(|t| t.iter().any(|t| t == kind.name()))).collect();
    let asked = if named.is_empty() { Kind::ALL.to_vec() } else { named };
    let mut batch = lock(shared);
    if batch.running {
        return shown(&batch, sandbox.as_deref());
    }
    let mut waiting = Vec::new();
    (batch.running, batch.cleaned) = (true, false);
    for (at, kind) in Kind::ALL.into_iter().enumerate() {
        let status = site.status(kind);
        let installed = !site.sandbox && status["installed"] == true;
        batch.items[at] = item(installed, status);
        if asked.contains(&kind) && !installed {
            (batch.items[at]["running"], batch.items[at]["percent"], batch.items[at]["message"]) = (json!(true), json!(1), json!("Queued..."));
            waiting.push(kind);
        }
    }
    let answer = shown(&batch, sandbox.as_deref());
    drop(batch);
    let shared = Arc::clone(shared);
    std::thread::spawn(move || {
        waiting.reverse();
        let waiting = Mutex::new(waiting);
        std::thread::scope(|scope| {
            for _ in 0..AT_ONCE {
                scope.spawn(|| loop {
                    let next = lock(&waiting).pop();
                    let Some(kind) = next else { return };
                    one(&shared, &site, kind);
                });
            }
        });
        if site.sandbox {
            // Only a test of the setup: the files go, the result stays on show.
            for kind in Kind::ALL {
                remove(&site.folder(kind));
            }
        }
        let mut batch = lock(&shared);
        (batch.running, batch.cleaned) = (false, site.sandbox);
    });
    answer
}

fn one(shared: &Mutex<Batch>, site: &Site, kind: Kind) {
    let at = kind as usize;
    let done = site.install(kind, &|percent, message| {
        let item = &mut lock(shared).items[at];
        (item["percent"], item["message"]) = (json!(percent.clamp(0, 100)), json!(message));
    });
    let mut batch = lock(shared);
    let item = &mut batch.items[at];
    item["running"] = json!(false);
    match done {
        Ok(status) => {
            item["installed"] = json!(status["installed"] != false);
            (item["percent"], item["message"], item["error"], item["status"]) = (json!(100), json!("Installed and verified"), Value::Null, status);
        }
        Err(why) => {
            log(&site.log, "WARN", &format!("[INSTALL_FAILED] {}: {why}", kind.name()), Value::Null);
            (item["installed"], item["message"], item["error"]) = (json!(false), json!(format!("Failed: {why}")), json!(why));
        }
    }
}

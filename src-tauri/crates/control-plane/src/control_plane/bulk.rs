//! Pause all, Resume all and Stop all for the downloads this process runs itself.
use super::router::{RouteDecision, RustControlPlane};
use serde_json::{json, Value};

const ACTIVE: &[&str] = &["resolving", "preflight", "downloading", "verifying", "retrying"];

impl RustControlPlane {
    /// Applies a `tasks_*_all` call to native downloads. The result says which were changed
    /// (`affected_ids`), which could not be (`skipped`), and whether the engine has work left to do.
    /// `None` when the method is another one or there is no store.
    pub fn bulk_native(&self, method: &str) -> Result<Option<Value>, String> {
        let (action, single) = match method {
            "tasks_pause_all" => ("pause", "pause_task"),
            "tasks_resume_all" => ("resume", "resume_task"),
            "tasks_stop_all" => ("stop", "cancel_task"),
            _ => return Ok(None),
        };
        let Some(store) = self.store()? else { return Ok(None) };
        let orch_mode = self.orchestrator_mode();
        let authoritative = orch_mode == crate::orchestrator::OrchestratorMode::RustAuthoritative;
        let mut engine_needed = action == "resume" && store.flag("engine_paused")?;
        if engine_needed && orch_mode.rust_pump_enabled() {
            if let Ok(Some(orch)) = self.ensure_orchestrator() {
                orch.set_engine_paused(false)?;
                engine_needed = false;
            }
        }
        let mut native = Vec::new();
        for task in store.list_tasks()? {
            let (id, state) = (task["id"].as_str().unwrap_or_default(), task["state"].as_str().unwrap_or_default());
            let concerned = match action {
                "pause" => ACTIVE.contains(&state) || state == "queued",
                "resume" => state == "paused",
                _ => ACTIVE.contains(&state) || matches!(state, "queued" | "paused" | "needs_user"),
            };
            if !concerned {
                continue;
            }
            if (authoritative || task["backend"] == "rust-direct") && self.direct.path.get().is_some() {
                native.push(id.to_owned());
            } else {
                engine_needed = true;
            }
        }
        // Stopping waits for each transfer to confirm, so do them together; there are at most
        // `maxConcurrent` running. Resuming is in order, because each start uses up a free slot.
        let run = |id: &String| self.try_handle_native(single, &json!({ "id": id }), true);
        let outcomes: Vec<_> = if action == "resume" {
            native.iter().map(run).collect()
        } else {
            std::thread::scope(|scope| {
                let jobs: Vec<_> = native.iter().map(|id| scope.spawn(move || run(id))).collect();
                jobs.into_iter().map(|j| j.join().unwrap_or_else(|_| Err("bulk action crashed".into()))).collect()
            })
        };
        let (mut affected, mut skipped) = (Vec::new(), Vec::new());
        for (id, outcome) in native.into_iter().zip(outcomes) {
            match outcome {
                Ok(RouteDecision::Handled(_)) => affected.push(id),
                // No free slot, a schedule or a queue rule: the engine's scheduler decides.
                Ok(RouteDecision::ForwardToPython { .. }) => engine_needed = true,
                Err(reason) => skipped.push(json!({ "id": id, "reason": reason })),
            }
        }
        Ok(Some(json!({
            "action": action, "affected_count": affected.len(), "skipped_count": skipped.len(),
            "affected_ids": affected, "skipped": skipped, "engine_needed": engine_needed,
        })))
    }
}

/// The ids the engine must leave alone: they were handled here, successfully or not.
pub fn bulk_handled_ids(native: &Value) -> Vec<Value> {
    let skipped = native["skipped"].as_array().into_iter().flatten().map(|s| s["id"].clone());
    native["affected_ids"].as_array().into_iter().flatten().cloned().chain(skipped).collect()
}

pub fn merge_bulk(engine: &mut Value, native: &Value) {
    for (list, count) in [("affected_ids", "affected_count"), ("skipped", "skipped_count")] {
        let mut all = native[list].as_array().cloned().unwrap_or_default();
        all.extend(engine[list].as_array().cloned().unwrap_or_default());
        engine[count] = json!(all.len());
        engine[list] = Value::Array(all);
    }
}

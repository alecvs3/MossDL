//! Downloads the orchestrator gave to the Python engine, from the handover until they end.
//!
//! The engine queues, retries and stops these itself, so the pump leaves them alone and Pause, Cancel
//! and Resume go to it. Kept in memory: the engine and this list never outlive each other's process.

use crate::orchestrator::db_actor::DbActor;
use crate::orchestrator::is_rust_lease;
use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::sync::Mutex;

#[derive(Clone, Copy, PartialEq, Eq)]
enum Phase {
    /// The engine was asked; the row still says "paused".
    Asked,
    Taken,
}

/// Who has to act on a request to pause, cancel or start.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Control {
    /// Done here; whether the download changed.
    Done(bool),
    /// The Python engine runs the download, so the request has to go there.
    Engine,
}

#[derive(Default)]
pub struct EngineRuns(Mutex<HashMap<String, Phase>>);

/// States that end the engine's hold. `needs_user` does not: the engine goes on once it has the answer.
fn ended(state: &str) -> bool {
    matches!(state, "paused" | "completed" | "failed" | "canceled")
}

fn active(state: &str) -> bool {
    matches!(state, "resolving" | "preflight" | "downloading" | "verifying" | "postprocessing" | "retrying")
}

impl EngineRuns {
    fn map(&self) -> std::sync::MutexGuard<'_, HashMap<String, Phase>> {
        self.0.lock().unwrap_or_else(|p| p.into_inner())
    }

    pub(super) fn asked(&self, task_id: &str) {
        self.map().insert(task_id.to_owned(), Phase::Asked);
    }

    pub(super) fn taken(&self, task_id: &str) {
        self.map().insert(task_id.to_owned(), Phase::Taken);
    }

    pub(super) fn remove(&self, task_id: &str) {
        self.map().remove(task_id);
    }

    pub(super) fn ids(&self) -> HashSet<String> {
        self.map().keys().cloned().collect()
    }

    /// The engine process is gone. The ones it had; those it is just being asked to take stay.
    pub(super) fn engine_gone(&self) -> Vec<String> {
        let mut map = self.map();
        let gone = map.iter().filter(|(_, phase)| **phase == Phase::Taken).map(|(id, _)| id.clone()).collect();
        map.retain(|_, phase| *phase == Phase::Asked);
        gone
    }

    /// Without a running engine only one that is just starting for this download can still have it.
    pub(super) fn being_asked(&self, task_id: &str) -> bool {
        let mut map = self.map();
        if map.get(task_id) == Some(&Phase::Taken) {
            map.remove(task_id);
        }
        map.contains_key(task_id)
    }

    /// Whether the engine has this download now. Forgets one that has ended.
    pub(super) fn has(&self, db: &DbActor, task_id: &str) -> Result<bool, String> {
        let task = db.store().get_task(task_id)?.unwrap_or(Value::Null);
        let state = task["state"].as_str().unwrap_or("canceled");
        let mut map = self.map();
        match map.get(task_id) {
            Some(Phase::Taken) if ended(state) => {
                map.remove(task_id);
                Ok(false)
            }
            Some(_) => Ok(true),
            // Started by the engine before the mode was changed.
            None => Ok(active(state) && task["lease_id"].is_string() && !is_rust_lease(task["lease_id"].as_str())),
        }
    }
}

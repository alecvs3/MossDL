//! The global and per-download speed limits, kept in step with transfer-core.
//!
//! A new transfer-core process knows none of them, so what was sent is remembered per process.

use crate::control_plane::core_session::CoreSession;
use crate::orchestrator::runner::SharedCoreSession;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::sync::{Arc, Mutex};

/// Limits in bytes per second as the pump last computed them; 0 or none is unlimited.
#[derive(Default)]
pub struct SpeedLimits {
    pub global: Mutex<Option<u64>>,
    pub tasks: Mutex<HashMap<String, u64>>,
}

impl SpeedLimits {
    pub(super) fn of_task(&self, task_id: &str) -> u64 {
        self.tasks.lock().unwrap_or_else(|p| p.into_inner()).get(task_id).copied().unwrap_or(0)
    }

    /// The download request with the limit that holds now.
    pub(super) fn apply_to(&self, task_id: &str, params: &mut Value) {
        params["transfer_bandwidth_bytes_per_second"] = match self.of_task(task_id) {
            0 => Value::Null,
            cap => json!(cap),
        };
    }

    /// Before anything else is asked of a new process.
    pub(super) fn first_request(&self, core: &mut CoreSession) -> Result<(), String> {
        match *self.global.lock().unwrap_or_else(|p| p.into_inner()) {
            Some(rate) => core.request("set_bandwidth", json!({ "bytes_per_second": rate })).map(drop),
            None => Ok(()),
        }
    }
}

/// What the pump has sent, and to which process.
#[derive(Default)]
pub(super) struct SentLimits {
    core: Option<u32>,
    global: Option<u64>,
    tasks: HashMap<String, u64>,
}

impl SentLimits {
    /// Send what changed. A limit that could not be sent is tried again on the next tick.
    pub fn sync(
        &mut self,
        limits: &Arc<SpeedLimits>,
        session: &SharedCoreSession,
        global: Option<u64>,
        tasks: HashMap<String, u64>,
    ) -> Result<(), String> {
        // Before the process is looked at: one that starts meanwhile then gets these.
        *limits.global.lock().unwrap_or_else(|p| p.into_inner()) = global;
        *limits.tasks.lock().unwrap_or_else(|p| p.into_inner()) = tasks.clone();
        let mut slot = session.lock().unwrap_or_else(|p| p.into_inner());
        if slot.as_mut().is_none_or(CoreSession::exited) {
            *self = Self::default();
            return Ok(());
        }
        let core = slot.as_mut().ok_or("transfer-core unavailable")?;
        if self.core != Some(core.pid()) {
            *self = Self { core: Some(core.pid()), ..Self::default() };
        }
        let rate = global.unwrap_or(0);
        if self.global != Some(rate) {
            core.request("set_bandwidth", json!({ "bytes_per_second": rate }))?;
            self.global = Some(rate);
        }
        self.tasks.retain(|id, _| tasks.contains_key(id));
        for (id, cap) in tasks {
            if self.tasks.get(&id) != Some(&cap) {
                core.request("set_transfer_bandwidth", json!({ "transfer_id": id, "bytes_per_second": cap }))?;
                self.tasks.insert(id, cap);
            }
        }
        Ok(())
    }
}

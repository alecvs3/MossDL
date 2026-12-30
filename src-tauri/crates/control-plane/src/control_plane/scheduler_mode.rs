//! Who starts the downloads: `general.orchestratorMode`, and what holds while the Python engine runs.

use crate::control_plane::store::RustTaskStore;
use crate::orchestrator::OrchestratorMode;
use serde_json::{json, Value};
use std::sync::atomic::Ordering;

/// Set once a profile was moved from the old default. Until then a stored "legacy" is nobody's choice:
/// the setting was never on a page, and saving any setting writes all of them.
const MOVED: &str = "scheduler_default_moved";

impl RustTaskStore {
    /// The mode in force. The engine reads its mode only when it starts, so a change waits until it ends;
    /// otherwise both sides could start the same download, or neither.
    pub fn scheduler_mode(&self) -> OrchestratorMode {
        if let Some(held) = *self.engine_mode.lock().unwrap_or_else(|p| p.into_inner()) {
            return held;
        }
        let settings = match self.get_settings() {
            Ok(settings) => settings,
            Err(e) => {
                eprintln!("[SCHEDULER_MODE_UNREAD] Using the default: {e}");
                Value::Null
            }
        };
        match OrchestratorMode::from_setting(settings["general"]["orchestratorMode"].as_str()) {
            // The shared default, which carried-over settings and a reset write too; it is nobody's choice.
            OrchestratorMode::RustDirect if self.rust_starts_all.load(Ordering::Acquire) => OrchestratorMode::RustAuthoritative,
            mode => mode,
        }
    }

    /// For the native app. The Tauri app keeps the shared default.
    pub(crate) fn let_rust_start_all(&self) {
        self.rust_starts_all.store(true, Ordering::Release);
    }

    /// The mode an engine is started with, or `None` once it is gone.
    pub(crate) fn hold_scheduler_mode(&self, mode: Option<OrchestratorMode>) {
        *self.engine_mode.lock().unwrap_or_else(|p| p.into_inner()) = mode;
    }

    /// Once per profile: a stored old default becomes the new one.
    pub(crate) fn move_scheduler_default(&self) -> Result<bool, String> {
        if self.get_setting(MOVED)?.is_some() {
            return Ok(false);
        }
        let old = self.get_setting("ui_settings")?.is_some_and(|all| all["general"]["orchestratorMode"] == "legacy");
        if old {
            self.update_settings(&json!({ "general": { "orchestratorMode": OrchestratorMode::default().as_str() } }))?;
        }
        self.set_setting(MOVED, &json!(true))?;
        Ok(old)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn store(name: &str) -> (RustTaskStore, std::path::PathBuf) {
        let dir = std::env::temp_dir().join(format!("mossdl-mode-{name}-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        (RustTaskStore::open_or_bootstrap(&dir.join("downloads.sqlite3")).unwrap(), dir)
    }

    #[test]
    fn a_stored_old_default_moves_once_and_a_later_choice_stays() {
        let (store, dir) = store("move");
        let choose = |mode: &str| store.update_settings(&json!({ "general": { "orchestratorMode": mode } })).unwrap();
        choose("legacy");
        assert!(store.move_scheduler_default().unwrap());
        assert_eq!(store.scheduler_mode(), OrchestratorMode::RustDirect);
        choose("legacy");
        assert!(!store.move_scheduler_default().unwrap());
        assert_eq!(store.scheduler_mode(), OrchestratorMode::Legacy);
        drop(store);
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn only_an_app_that_asks_lets_rust_start_everything() {
        let (store, dir) = store("app");
        let choose = |mode: &str| store.update_settings(&json!({ "general": { "orchestratorMode": mode } })).unwrap();
        assert_eq!(store.scheduler_mode(), OrchestratorMode::RustDirect);
        store.let_rust_start_all();
        assert_eq!(store.scheduler_mode(), OrchestratorMode::RustAuthoritative);
        choose("rust_direct"); // As a reset or carried-over settings write it.
        assert_eq!(store.scheduler_mode(), OrchestratorMode::RustAuthoritative);
        choose("legacy");
        assert_eq!(store.scheduler_mode(), OrchestratorMode::Legacy);
        drop(store);
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn a_change_waits_until_the_engine_ends() {
        let (store, dir) = store("hold");
        store.hold_scheduler_mode(Some(store.scheduler_mode()));
        store.update_settings(&json!({ "general": { "orchestratorMode": "rust_authoritative" } })).unwrap();
        assert_eq!(store.scheduler_mode(), OrchestratorMode::RustDirect);
        store.hold_scheduler_mode(None);
        assert_eq!(store.scheduler_mode(), OrchestratorMode::RustAuthoritative);
        drop(store);
        std::fs::remove_dir_all(dir).unwrap();
    }
}

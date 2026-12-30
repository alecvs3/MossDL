//! Opens the database at launch: recovers interrupted downloads, rescues a damaged file, and
//! says plainly when the data cannot be used.
use super::db_rescue;
use super::dev_log::DevLogSink;
use super::lock::EngineInstanceLock;
use super::store::{RustTaskStore, SchemaStatus, CURRENT_SCHEMA_VERSION};
use serde_json::{json, Value};
use std::path::Path;
use std::time::{Duration, Instant};

/// A copy that is just closing, for example during an update, needs a moment to let go.
const LOCK_WAIT: Duration = Duration::from_secs(3);

type Opened = (Option<EngineInstanceLock>, Option<RustTaskStore>, Option<String>);

/// The lock, the store, and the reason MossDL cannot work. Without a store and a reason, the
/// Python engine has to create or upgrade the database first.
pub(super) fn open_store(data_dir: &Path, db_path: &Path, dev_log: &DevLogSink) -> Opened {
    let log = |level: &str, subsystem: &str, message: String, context: Option<Value>| {
        eprintln!("[ControlPlane] {message}");
        dev_log.record(level, "control_plane", subsystem, &message, None, None, None, context, None);
    };
    let lock = match acquire(data_dir) {
        Ok(lock) => lock,
        Err(err) => {
            log("ERROR", "cp:startup", format!("Instance lock unavailable: {err}"), None);
            return (None, None, Some("MossDL's data is in use by another MossDL. Close it, then start MossDL again.".into()));
        }
    };
    let mut rescued = false;
    loop {
        let error = match open(db_path, &log) {
            Ok(Some(store)) => return (Some(lock), Some(store), None),
            Ok(None) => return (None, None, None), // the lock is dropped: Python needs it to migrate
            Err(error) => error,
        };
        if !rescued && db_rescue::is_damage(&error) {
            rescued = true;
            match db_rescue::rescue(db_path) {
                Ok(rescue) => log(
                    "ERROR",
                    "cp:rescue",
                    format!("Damaged database ({error}): kept as {}, {} rows restored", rescue.kept.display(), rescue.restored_rows),
                    Some(json!({ "damaged_tables": rescue.damaged_tables })),
                ),
                Err(err) => {
                    log("ERROR", "cp:rescue", format!("Damaged database ({error}) could not be replaced: {err}"), None);
                    let reason = format!("MossDL's data file is damaged and could not be replaced: {err}");
                    return (Some(lock), None, Some(reason));
                }
            }
            continue;
        }
        log("ERROR", "cp:startup", format!("Database cannot be used: {error}"), None);
        let reason = db_rescue::explain(&error, data_dir);
        return (reason.is_some().then_some(lock), None, reason);
    }
}

fn acquire(data_dir: &Path) -> Result<EngineInstanceLock, String> {
    let deadline = Instant::now() + LOCK_WAIT;
    loop {
        match EngineInstanceLock::acquire_in_dir(data_dir) {
            Err(_) if Instant::now() < deadline => std::thread::sleep(Duration::from_millis(100)),
            result => return result.map_err(|e| e.to_string()),
        }
    }
}

/// `None` when Python has to upgrade the database first.
fn open(db_path: &Path, log: &impl Fn(&str, &str, String, Option<Value>)) -> Result<Option<RustTaskStore>, String> {
    if let SchemaStatus::NeedsMigration { version } = RustTaskStore::check_schema_status(db_path)? {
        match RustTaskStore::snapshot_before_migration(db_path, version) {
            Ok(Some(bak)) => log("INFO", "cp:backup", format!("Saved pre-migration DB snapshot: {}", bak.display()), None),
            Ok(None) => {}
            Err(err) if db_rescue::is_damage(&err) => return Err(err),
            Err(err) => log("WARN", "cp:backup", format!("No pre-migration snapshot: {err}"), None),
        }
        log("INFO", "cp:startup", format!("Schema v{version} needs migration — deferring to Python"), None);
        return Ok(None);
    }
    let store = RustTaskStore::open_or_bootstrap(db_path)?;
    store.quick_check()?;
    match store.recover_on_startup() {
        Ok(rep) if rep.any_db_mutations() || rep.removed_partial_files > 0 || rep.cleaned_stray_temps > 0 => log(
            "INFO",
            "cp:recovery",
            format!(
                "Startup recovery: cleared={}, paused={}, reset_missing={}, leases={}, removed_parts={}, stray_temps={}, archives={}",
                rep.cleared_tasks, rep.paused_interrupted, rep.reset_missing_partials,
                rep.released_leases, rep.removed_partial_files, rep.cleaned_stray_temps, rep.requeued_archives
            ),
            None,
        ),
        Ok(_) => {}
        Err(err) if db_rescue::is_damage(&err) || db_rescue::explain(&err, db_path).is_some() => return Err(err),
        Err(err) => log("WARN", "cp:recovery", format!("Startup recovery warning: {err}"), None),
    }
    match store.move_scheduler_default() {
        Ok(true) => log("INFO", "cp:startup", "The Rust scheduler is on: the old default was stored".into(), None),
        Ok(false) => {}
        Err(err) => log("WARN", "cp:startup", format!("The stored scheduler mode was not checked: {err}"), None),
    }
    log("INFO", "cp:startup", format!("Ready (schema v{CURRENT_SCHEMA_VERSION}, db={})", db_path.display()), None);
    Ok(Some(store))
}

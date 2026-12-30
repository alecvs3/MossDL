//! Takes the settings of another MossDL folder into a new one. The other folder is only read.
//!
//! Settings, connections, accounts and queues come along; downloads, history and logs do not.
//! Passwords stay where they are: both folders point to the same entries of the system's password store.
use super::db_rescue::copy_table;
use super::store::{RustTaskStore, CURRENT_SCHEMA_VERSION};
use rusqlite::{params, Connection, OpenFlags};
use serde_json::{json, Value};
use std::path::Path;
use std::time::{SystemTime, UNIX_EPOCH};

const TABLES: &[&str] = &["settings", "route_profiles", "provider_accounts", "queues", "bandwidth_profiles", "plugin_health", "notification_sinks"];
/// About the downloads that stay behind, not a choice the person made.
const LEFT_BEHIND: &[&str] = &["engine_paused", "history_backfilled"];
const DATABASE: &str = "downloads.sqlite3";

/// Call before the engine starts, with no other MossDL on `to`. Does nothing when `to` was used before
/// or `from` holds nothing. The outcome waits in the new database as an event for the window.
pub fn carry_settings(from: &Path, to: &Path) -> Result<bool, String> {
    let (old, new) = (from.join(DATABASE), to.join(DATABASE));
    if new.exists() || !old.is_file() {
        return Ok(false);
    }
    std::fs::create_dir_all(to).map_err(|e| format!("could not create {}: {e}", to.display()))?;
    // Built under another name, so that a crash halfway leaves no half-filled database behind.
    let part = to.join("downloads.carrying.sqlite3");
    let carried = build(&old, &part).and_then(|()| std::fs::rename(&part, &new).map_err(|e| e.to_string()));
    let Err(error) = carried else { return Ok(true) };
    remove(&part)?;
    // Told once in the window. Without this the next start would simply find a database and say nothing.
    drop(RustTaskStore::open_or_bootstrap(&new)?);
    let conn = Connection::open(&new).map_err(|e| e.to_string())?;
    tell(&conn, "SettingsNotCarriedOver", json!({ "reason": error }))?;
    Err(error)
}

fn build(old: &Path, part: &Path) -> Result<(), String> {
    remove(part)?;
    let source = open_untouched(old)?;
    // One moment in time, also when the other MossDL is running and writing.
    source.execute_batch("BEGIN").map_err(|e| e.to_string())?;
    let version: i64 = source.query_row("PRAGMA user_version", [], |r| r.get(0)).map_err(|e| e.to_string())?;
    if version > CURRENT_SCHEMA_VERSION {
        return Err("the other MossDL is newer than this one".into());
    }
    drop(RustTaskStore::open_or_bootstrap(part)?);
    let mut fresh = Connection::open(part).map_err(|e| e.to_string())?;
    fresh.pragma_update(None, "foreign_keys", false).map_err(|e| e.to_string())?;
    let tx = fresh.transaction().map_err(|e| e.to_string())?;
    for table in TABLES {
        let exists: bool = source
            .query_row("SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?1)", [table], |r| r.get(0))
            .map_err(|e| e.to_string())?;
        if !exists {
            eprintln!("[ControlPlane] [CARRY_OVER] {table} skipped: schema v{version} has no such table");
            continue;
        }
        let (_, whole) = copy_table(&source, &tx, table)?;
        if !whole {
            return Err(format!("{table} could not be read completely"));
        }
    }
    for key in LEFT_BEHIND {
        tx.execute("DELETE FROM settings WHERE key=?1", [key]).map_err(|e| e.to_string())?;
    }
    tell(&tx, "SettingsCarriedOver", json!({}))?;
    tx.commit().map_err(|e| e.to_string())?;
    // Everything into the one file that is renamed.
    fresh.execute_batch("PRAGMA wal_checkpoint(TRUNCATE); PRAGMA journal_mode=DELETE;").map_err(|e| e.to_string())
}

/// SQLite may create a -shm file even when it only reads. Without a -wal file there is nothing it
/// needs one for, and with one the -shm file is there as well.
fn open_untouched(path: &Path) -> Result<Connection, String> {
    let mut wal = path.as_os_str().to_owned();
    wal.push("-wal");
    let flags = OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_URI;
    let open = if Path::new(&wal).exists() {
        Connection::open_with_flags(path, flags)
    } else {
        let address = url::Url::from_file_path(path).map_err(|()| format!("{} is not a full path", path.display()))?;
        Connection::open_with_flags(format!("{address}?immutable=1"), flags)
    };
    open.map_err(|e| format!("could not open {}: {e}", path.display()))
}

fn tell(conn: &Connection, event: &str, payload: Value) -> Result<(), String> {
    let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_secs_f64();
    conn.execute("INSERT INTO event_outbox(event_type, payload_json, created_at) VALUES (?1, ?2, ?3)", params![event, payload.to_string(), now])
        .map(drop)
        .map_err(|e| e.to_string())
}

/// Removes what an interrupted try left. Only this module uses the name.
fn remove(part: &Path) -> Result<(), String> {
    for suffix in ["", "-wal", "-shm", "-journal"] {
        let mut path = part.as_os_str().to_owned();
        path.push(suffix);
        match std::fs::remove_file(&path) {
            Err(e) if e.kind() != std::io::ErrorKind::NotFound => return Err(format!("could not clear an earlier try: {e}")),
            _ => {}
        }
    }
    Ok(())
}

#[cfg(test)]
#[path = "carry_over_tests.rs"]
mod tests;

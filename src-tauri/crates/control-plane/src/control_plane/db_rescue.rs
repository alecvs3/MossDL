//! A damaged database must not stop MossDL. The damaged file is kept under another name and
//! every row that can still be read is copied into a fresh database.
use super::store::RustTaskStore;
use rusqlite::types::Value as Sql;
use rusqlite::{params_from_iter, Connection, OpenFlags};
use serde_json::json;
use std::collections::HashSet;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

/// Rebuilt or meaningless in a new database.
const SKIPPED_TABLES: &[&str] = &["event_outbox", "notification_deliveries", "transfer_leases"];

#[derive(Debug)]
pub(super) struct Rescue {
    pub kept: PathBuf,
    pub restored_rows: usize,
    pub damaged_tables: Vec<String>,
}

pub(super) fn is_damage(error: &str) -> bool {
    error.contains("malformed") || error.contains("file is not a database")
}

/// Why an undamaged database cannot be used, in words for the person using MossDL.
pub(super) fn explain(error: &str, data_dir: &Path) -> Option<String> {
    let lower = error.to_lowercase();
    if lower.contains("future schema version") {
        return Some("Your MossDL data was saved by a newer version. Update MossDL to open it. Nothing was changed.".into());
    }
    if lower.contains("readonly") || lower.contains("read-only") || lower.contains("unable to open database file") {
        return Some(format!(
            "MossDL can't write to its data folder ({}). Allow writing there, then start MossDL again.",
            data_dir.display()
        ));
    }
    if lower.contains("locked") || lower.contains("busy") {
        return Some("Another program is using MossDL's data. Close it, then start MossDL again.".into());
    }
    None
}

fn with_suffix(path: &Path, suffix: &str) -> PathBuf {
    let mut name = path.as_os_str().to_owned();
    name.push(suffix);
    name.into()
}

/// Call with the instance lock held and no connection open.
pub(super) fn rescue(db_path: &Path) -> Result<Rescue, String> {
    let stamp = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_millis();
    let kept = db_path.with_file_name(format!("downloads.damaged-{stamp}.sqlite3"));
    std::fs::rename(db_path, &kept).map_err(|e| format!("could not set the damaged database aside: {e}"))?;
    for suffix in ["-wal", "-shm"] {
        let side = with_suffix(db_path, suffix);
        if side.exists() {
            std::fs::rename(&side, with_suffix(&kept, suffix))
                .map_err(|e| format!("could not set the damaged database aside: {e}"))?;
        }
    }
    drop(RustTaskStore::open_or_bootstrap(db_path)?);
    let mut rescue = Rescue { kept, restored_rows: 0, damaged_tables: Vec::new() };
    let mut fresh = Connection::open(db_path).map_err(|e| e.to_string())?;
    fresh.pragma_update(None, "foreign_keys", false).map_err(|e| e.to_string())?;
    let tables: Vec<String> = names(&fresh, "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT LIKE 'sqlite_%'")?;
    let tx = fresh.transaction().map_err(|e| e.to_string())?;
    match Connection::open_with_flags(&rescue.kept, OpenFlags::SQLITE_OPEN_READ_ONLY) {
        Ok(old) => {
            for table in tables.iter().filter(|t| !SKIPPED_TABLES.contains(&t.as_str())) {
                let (rows, whole) = copy_table(&old, &tx, table)?;
                rescue.restored_rows += rows;
                if !whole {
                    rescue.damaged_tables.push(table.clone());
                }
            }
        }
        Err(_) => rescue.damaged_tables = tables,
    }
    tx.execute(
        "INSERT INTO event_outbox(event_type, payload_json, created_at) VALUES ('DatabaseRescued', ?1, ?2)",
        rusqlite::params![
            json!({"kept": rescue.kept, "restored_rows": rescue.restored_rows}).to_string(),
            stamp as f64 / 1000.0
        ],
    )
    .map_err(|e| e.to_string())?;
    tx.commit().map_err(|e| e.to_string())?;
    Ok(rescue)
}

fn names(conn: &Connection, sql: &str) -> Result<Vec<String>, String> {
    let mut stmt = conn.prepare(sql).map_err(|e| e.to_string())?;
    let rows = stmt.query_map([], |r| r.get(0)).map_err(|e| e.to_string())?;
    rows.collect::<Result<_, _>>().map_err(|e| e.to_string())
}

/// Copy what can be read, from the front and then from the back past any unreadable page.
/// The flag is false when something could not be read.
pub(super) fn copy_table(old: &Connection, fresh: &Connection, table: &str) -> Result<(usize, bool), String> {
    let info = format!("SELECT name FROM pragma_table_info('{table}')");
    let wanted: HashSet<String> = names(fresh, &info)?.into_iter().collect();
    let Ok(columns) = names(old, &info) else { return Ok((0, false)) };
    let columns: Vec<String> = columns.into_iter().filter(|c| wanted.contains(c)).map(|c| format!("\"{c}\"")).collect();
    if columns.is_empty() {
        return Ok((0, false));
    }
    let list = columns.join(",");
    let marks = vec!["?"; columns.len()].join(",");
    let mut insert = fresh
        .prepare(&format!("INSERT OR REPLACE INTO \"{table}\" ({list}) VALUES ({marks})"))
        .map_err(|e| e.to_string())?;
    let mut copied = HashSet::new();
    for order in ["ASC", "DESC"] {
        let Ok(mut select) = old.prepare(&format!("SELECT rowid,{list} FROM \"{table}\" ORDER BY rowid {order}")) else {
            return Ok((copied.len(), false));
        };
        let Ok(mut rows) = select.query([]) else { continue };
        let finished = loop {
            let row = match rows.next() {
                Ok(Some(row)) => row,
                Ok(None) => break true,
                Err(_) => break false,
            };
            let values = (0..=columns.len()).map(|i| row.get::<_, Sql>(i)).collect::<Result<Vec<_>, _>>();
            // An unreadable or invalid row is left out; the rest still counts.
            let Ok(mut values) = values else { continue };
            let Sql::Integer(rowid) = values.remove(0) else { continue };
            if !copied.contains(&rowid) && insert.execute(params_from_iter(values)).is_ok() {
                copied.insert(rowid);
            }
        };
        if finished {
            return Ok((copied.len(), true));
        }
    }
    Ok((copied.len(), false))
}

#[cfg(test)]
#[path = "db_rescue_tests.rs"]
mod tests;

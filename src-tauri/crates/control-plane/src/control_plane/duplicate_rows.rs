//! Downloads that are in the list twice, as `engine/duplicates.py::copies` finds them.

use super::store::RustTaskStore;
use crate::wave1::download_key::download_key;
use rusqlite::params;
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::{Path, PathBuf};
use url::Url;

const TABLE: &str = "CREATE TABLE IF NOT EXISTS download_keys (task_id TEXT NOT NULL, source_url TEXT NOT NULL, key TEXT NOT NULL,
  PRIMARY KEY(task_id, source_url), FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE);
  CREATE INDEX IF NOT EXISTS idx_download_keys_key ON download_keys(key);";
const OVER: &[&str] = &["completed", "failed", "canceled"];

struct Row {
    id: String,
    state: String,
    done: i64,
    group: (String, String, Option<i64>, String),
}

/// Ids to remove so that each download is left once. Copies made with "Add anyway" stay.
pub fn copies(store: &RustTaskStore) -> Result<Vec<String>, String> {
    let text = |e: rusqlite::Error| e.to_string();
    let (rows, keys) = store.with_conn(|c| {
        fill(c)?;
        let mut st = c.prepare("SELECT id, state, completed_bytes, selection_json, browser_context_json, package_part_number FROM tasks").map_err(text)?;
        let rows: Vec<(Row, bool)> = st.query_map([], |r| {
            let context: Value = r.get::<_, Option<String>>(4)?.and_then(|s| serde_json::from_str(&s).ok()).unwrap_or(Value::Null);
            let selection: Value = r.get::<_, Option<String>>(3)?.and_then(|s| serde_json::from_str(&s).ok()).unwrap_or(Value::Null);
            let mut chosen: Vec<String> = selection.as_array().into_iter().flatten()
                .map(|v| v.as_str().map_or_else(|| v.to_string(), String::from)).collect();
            chosen.sort();
            let media = context.get("media_options").filter(|m| !empty(m)).map_or(Value::Null, |m| without_secrets(m, ""));
            let anyway = context.get("add_anyway").is_some_and(|v| !empty(v));
            Ok((Row {
                id: r.get(0)?, state: r.get(1)?, done: r.get(2)?,
                group: (json!(chosen).to_string(), sorted(&media).to_string(), r.get(5)?, context["link_label"].to_string()),
            }, anyway))
        }).map_err(text)?.collect::<Result<_, _>>().map_err(text)?;
        let mut st = c.prepare("SELECT key, task_id FROM download_keys").map_err(text)?;
        let keys: Vec<(String, String)> = st.query_map([], |r| Ok((r.get(0)?, r.get(1)?))).map_err(text)?.collect::<Result<_, _>>().map_err(text)?;
        Ok((rows, keys))
    })?;
    let rows: Vec<Row> = rows.into_iter().filter(|(_, anyway)| !anyway).map(|(row, _)| row).collect();
    let by_id: HashMap<&str, usize> = rows.iter().enumerate().map(|(i, r)| (r.id.as_str(), i)).collect();
    let mut order = Vec::new();
    let mut groups: HashMap<(String, &(String, String, Option<i64>, String)), Vec<usize>> = HashMap::new();
    for (key, id) in keys {
        let Some(&at) = by_id.get(id.as_str()) else { continue };
        let name = (key, &rows[at].group);
        let group = groups.entry(name.clone()).or_insert_with(|| {
            order.push(name);
            Vec::new()
        });
        if !group.contains(&at) {
            group.push(at);
        }
    }
    let mut extra: HashSet<usize> = HashSet::new();
    for name in &order {
        let left: Vec<usize> = groups[name].iter().copied().filter(|at| !extra.contains(at)).collect();
        if left.len() < 2 {
            continue;
        }
        let mut best = (left[0], progress(store, &rows[left[0]])?);
        for &at in &left[1..] {
            let value = progress(store, &rows[at])?;
            if value > best.1 {
                best = (at, value);
            }
        }
        extra.extend(left.into_iter().filter(|at| *at != best.0));
    }
    Ok(rows.iter().enumerate().filter(|(i, _)| extra.contains(i)).map(|(_, r)| r.id.clone()).collect())
}

/// Give every download a key for its present address.
fn fill(c: &rusqlite::Connection) -> Result<(), String> {
    let text = |e: rusqlite::Error| e.to_string();
    c.execute_batch(TABLE).map_err(text)?;
    let mut st = c.prepare("SELECT t.id, t.source_url FROM tasks t LEFT JOIN download_keys k
        ON k.task_id=t.id AND k.source_url=t.source_url WHERE k.task_id IS NULL").map_err(text)?;
    let missing: Vec<(String, String)> = st.query_map([], |r| Ok((r.get(0)?, r.get(1)?))).map_err(text)?.collect::<Result<_, _>>().map_err(text)?;
    let tx = c.unchecked_transaction().map_err(text)?;
    for (id, url) in missing {
        tx.execute("INSERT OR IGNORE INTO download_keys VALUES (?1,?2,?3)", params![id, url, download_key(&url)]).map_err(text)?;
    }
    tx.commit().map_err(text)
}

/// Finished with its file beats bytes so far beats still going.
fn progress(store: &RustTaskStore, row: &Row) -> Result<(bool, i64, bool), String> {
    if row.state != "completed" {
        return Ok((false, row.done, !OVER.contains(&row.state.as_str())));
    }
    let there = finished_path(store, &row.id)?.is_some();
    Ok((there, if there { row.done } else { 0 }, false))
}

/// Where a finished download is now; the unpacked folder when only the archive was cleared away.
pub fn finished_path(store: &RustTaskStore, id: &str) -> Result<Option<PathBuf>, String> {
    let recorded = store.task_files(id)?;
    if !recorded.is_empty() && recorded.iter().all(|(path, _)| path.exists()) {
        return Ok(Some(recorded[0].0.clone()));
    }
    if recorded.len() < 2 {
        if let Some(path) = store.get_task(id)?.and_then(|task| super::router::completed_task_path(&task)).filter(|p| p.exists()) {
            return Ok(Some(path));
        }
    }
    Ok(store.list_archive_jobs(Some(id))?.into_iter()
        .filter(|job| job["state"] == "completed")
        .filter_map(|job| job["output_directory"].as_str().map(PathBuf::from))
        .find(|dir| dir.is_dir()))
}

/// Partial files a download could own, to leave those alone that another copy is still writing.
pub fn partial_files(task: &Value) -> HashSet<String> {
    let mut out = HashSet::new();
    let mut names: Vec<PathBuf> = task["display_name"].as_str().map(PathBuf::from).into_iter().collect();
    for item in task["resolved"].as_array().into_iter().flatten() {
        let (relative, name) = (item["relative_path"].as_str().unwrap_or(""), item["display_name"].as_str().unwrap_or(""));
        names.extend([PathBuf::from(relative), PathBuf::from(name), Path::new(relative).join(name)]);
    }
    for base in ["destination", "folder_path"].iter().filter_map(|k| task[*k].as_str()).filter(|s| !s.is_empty()) {
        for name in names.iter().filter(|n| !n.as_os_str().is_empty()) {
            let path = Path::new(base).join(name).components().collect::<PathBuf>();
            let path = path.to_string_lossy().into_owned();
            out.insert(if cfg!(windows) { path.to_lowercase() } else { path });
        }
    }
    out
}

fn empty(value: &Value) -> bool {
    match value {
        Value::Null => true,
        Value::Bool(b) => !b,
        Value::Number(n) => n.as_f64() == Some(0.0),
        Value::String(s) => s.is_empty(),
        Value::Array(a) => a.is_empty(),
        Value::Object(o) => o.is_empty(),
    }
}

/// Keys in order, so two spellings of the same options are equal.
fn sorted(value: &Value) -> Value {
    match value {
        Value::Object(map) => {
            let ordered: BTreeMap<_, _> = map.iter().map(|(k, v)| (k.clone(), sorted(v))).collect();
            json!(ordered)
        }
        Value::Array(items) => items.iter().map(sorted).collect(),
        other => other.clone(),
    }
}

/// Tokens and signed addresses change from one visit to the next, so they do not count.
fn without_secrets(value: &Value, key: &str) -> Value {
    const SECRET: &[&str] = &["authorization", "proxy-authorization", "cookie", "cookies", "set-cookie", "x-api-key", "token", "access_token", "refresh_token"];
    const SIGNED: &[&str] = &["sig", "signature", "token", "expires", "expiry", "x-amz-signature", "x-amz-credential", "x-amz-security-token"];
    let low = key.to_lowercase();
    if SECRET.contains(&low.as_str()) || ["direct_url", "signed_url", "final_url"].contains(&low.as_str()) {
        return Value::Null;
    }
    match value {
        Value::Object(map) => Value::Object(map.iter().filter(|(k, _)| !SECRET.contains(&k.to_lowercase().as_str()))
            .map(|(k, v)| (k.clone(), without_secrets(v, k))).collect()),
        Value::Array(items) => items.iter().map(|v| without_secrets(v, key)).collect(),
        Value::String(s) if s.starts_with("http://") || s.starts_with("https://") => {
            let Ok(mut url) = Url::parse(s) else { return value.clone() };
            let kept: Vec<(String, String)> = url.query_pairs().filter(|(k, _)| !SIGNED.contains(&k.to_lowercase().as_str())).map(|(k, v)| (k.into(), v.into())).collect();
            if kept.len() == url.query_pairs().count() {
                return value.clone();
            }
            url.set_fragment(None);
            if kept.is_empty() { url.set_query(None) } else { url.query_pairs_mut().clear().extend_pairs(kept); }
            json!(url.as_str())
        }
        other => other.clone(),
    }
}

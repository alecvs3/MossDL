//! Wave 3 native Rust control-plane RPCs (read & maintenance paths).
//! Handled natively when schema-v8 store is attached and Python is asleep.

use super::store::RustTaskStore;
use super::win_fs;
use rusqlite::{params, params_from_iter};
use serde_json::{json, Map, Value};
use std::collections::HashMap;
use std::fs::OpenOptions;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use url::Url;

const WRITE_TEST_TIMEOUT: Duration = Duration::from_secs(2);
static PROBE_SEQ: AtomicU64 = AtomicU64::new(1);

pub fn try_handle(store: &RustTaskStore, method: &str, params: &Value) -> Result<Option<Value>, String> {
    let val = match method {
        "list_accounts" => {
            let mut rows = store.list_accounts()?;
            if let Some(pid) = non_empty_str(params.get("provider_id")) {
                rows.retain(|r| r.get("provider_id").and_then(Value::as_str) == Some(pid));
            }
            Value::Array(rows)
        }
        "list_notification_sinks" => Value::Array(store.list_notification_sinks()?),
        "delete_notification_sink" => {
            let id = params.get("id").and_then(Value::as_str).ok_or("notification sink id is required")?;
            let n = store.with_conn(|c| c.execute("DELETE FROM notification_sinks WHERE id=?1", [id]).map_err(|e| e.to_string()))?;
            if n == 0 { return Err("notification sink not found".into()); }
            json!({ "deleted": id })
        }
        "list_bandwidth_profiles" => {
            let mut rows = store.list_bandwidth_profiles()?;
            if let Some(scope) = non_empty_str(params.get("scope")) {
                rows.retain(|r| r.get("scope").and_then(Value::as_str) == Some(scope));
            }
            if let Some(sk) = params.get("scope_key").filter(|v| !v.is_null()).and_then(Value::as_str) {
                rows.retain(|r| r.get("scope_key").and_then(Value::as_str) == Some(sk));
            }
            Value::Array(rows)
        }
        "list_linkgrabber" => {
            let mut rows = store.list_links()?;
            if let Some(st) = non_empty_str(params.get("state")) {
                rows.retain(|r| r.get("state").and_then(Value::as_str) == Some(st));
            }
            if let Some(q) = non_empty_str(params.get("query")).map(str::to_ascii_lowercase) {
                rows.retain(|r| ["url", "title", "provider_id"].iter().any(|k| {
                    r.get(*k).and_then(Value::as_str).is_some_and(|s| s.to_ascii_lowercase().contains(&q))
                }));
            }
            Value::Array(rows)
        }
        "linkgrabber_clear" => {
            let state = non_empty_str(params.get("state"));
            let n = store.with_conn(|c| match state {
                Some(st) => c.execute("DELETE FROM link_grabber WHERE state=?1", [st]),
                None => c.execute("DELETE FROM link_grabber", []),
            }.map_err(|e| e.to_string()))?;
            if n > 0 { store.bump_links_rev(); }
            json!({ "cleared": true })
        }
        "linkgrabber_delete" => {
            let id = params.get("id").and_then(Value::as_str).ok_or("link id is required")?;
            store.with_conn(|c| c.execute("DELETE FROM link_grabber WHERE id=?1", [id]).map_err(|e| e.to_string()))?;
            store.bump_links_rev();
            json!({ "deleted": id })
        }
        "capture_dismiss" => {
            let ids = json_str_list(params.get("batch_ids"), usize::MAX);
            if !ids.is_empty() {
                let now = now_secs();
                store.with_conn(|c| {
                    for id in &ids {
                        c.execute("UPDATE capture_batches SET state='dismissed', acknowledged=1, updated_at=?1 WHERE batch_id=?2", params![now, id])
                            .map_err(|e| e.to_string())?;
                    }
                    Ok(())
                })?;
            }
            json!({ "dismissed": ids })
        }
        "list_collection_plans" => store.with_conn(|c| {
            let mut st = c.prepare("SELECT plan_json FROM collection_plans ORDER BY updated_at DESC").map_err(|e| e.to_string())?;
            let rows = st.query_map([], |r| r.get::<_, String>(0)).map_err(|e| e.to_string())?;
            let mut out = Vec::new();
            for raw in rows {
                let text = raw.map_err(|e| e.to_string())?;
                out.push(serde_json::from_str::<Value>(&text).map_err(|e| e.to_string())?);
            }
            Ok(Value::Array(out))
        })?,
        "captcha_history" => handle_captcha_history(store, params)?,
        "shortlink_history" => handle_shortlink_history(store, params)?,
        "task_activity_counts" => handle_task_activity_counts(store, params)?,
        "validate_download_directory" => handle_validate_download_directory(store, params),
        "browser_session_clear" => {
            let clean = params.get("domain").and_then(Value::as_str).unwrap_or("").trim().to_ascii_lowercase();
            if clean.is_empty() {
                json!({ "cleared": false, "domain": "" })
            } else {
                let mut meta = match store.get_setting("browser_shared_sessions")? { Some(Value::Object(m)) => m, _ => Map::new() };
                meta.remove(&clean);
                store.set_setting("browser_shared_sessions", &Value::Object(meta))?;
                json!({ "cleared": true, "domain": clean })
            }
        }
        _ => return Ok(None),
    };
    Ok(Some(val))
}

fn handle_captcha_history(store: &RustTaskStore, params: &Value) -> Result<Value, String> {
    let limit = params.get("limit").and_then(Value::as_i64).unwrap_or(200).clamp(1, 1000);
    let now = now_secs();
    store.with_conn(|c| {
        let mut st = c.prepare(
            "SELECT c.*, t.display_name AS task_name, t.source_url AS task_url
             FROM captcha_challenges c LEFT JOIN tasks t ON t.id = c.task_id
             ORDER BY c.created_at DESC LIMIT ?1",
        ).map_err(|e| e.to_string())?;
        let cols: Vec<String> = st.column_names().into_iter().map(String::from).collect();
        let rows = st.query_map([limit], |r| super::store::row_to_generic_object(r, &cols)).map_err(|e| e.to_string())?;
        let rows = rows.collect::<Result<Vec<_>, _>>().map_err(|e| e.to_string())?;
        Ok(rows.iter().map(|row| captcha_entry(row, now)).collect())
    })
}

/// What the app shows of one stored captcha; never its parameters or its answer.
pub(super) fn captcha_entry(row: &Value, now: f64) -> Value {
    let cp: Value = row["params_json"].as_str().and_then(|s| serde_json::from_str(s).ok()).unwrap_or_else(|| json!({}));
    let low = row["captcha_type"].as_str().unwrap_or("").to_ascii_lowercase();
    let ctype = low.strip_prefix("captchatype.").unwrap_or(&low);
    let solver_id = row["solver_id"].as_str();
    let page_url = non_empty_str(cp.get("page_url")).or_else(|| non_empty_str(cp.get("url"))).map(public_url);
    let time = |key: &str| row[key].as_f64().filter(|t| *t != 0.0);
    let duration = time("created_at").zip(time("resolved_at")).map(|(a, b)| b - a);
    json!({
        "id": row["id"], "task_id": row["task_id"],
        "task_name": non_empty_str(row.get("task_name")).or(row["task_url"].as_str()), "provider_id": row["provider_id"],
        "host": non_empty_str(cp.get("host")).or_else(|| non_empty_str(cp.get("origin_host"))),
        "captcha_type": ctype, "type_label": captcha_type_label(ctype), "vendor": captcha_vendor(ctype),
        "status": row["status"],
        "outcome": captcha_outcome(row["status"].as_str().unwrap_or("pending"), row["expires_at"].as_f64(), now),
        "solver_id": solver_id,
        "solver_label": non_empty_str(cp.get("browser_engine")).or(solver_id).and_then(solver_label),
        "error": row["error"], "created_at": row["created_at"], "resolved_at": row["resolved_at"],
        "duration_seconds": duration, "retry_count": row["retry_count"].as_i64().unwrap_or(0),
        "page_url": page_url, "group_id": cp["group_id"],
    })
}

fn handle_shortlink_history(store: &RustTaskStore, params: &Value) -> Result<Value, String> {
    let limit = params.get("limit").and_then(Value::as_i64).unwrap_or(30).clamp(1, 200);
    struct Chain { task_id: String, task_name: Option<String>, task_state: Option<String>, updated_at: f64, hops: Vec<(i64, Value, bool)> }
    store.with_conn(|c| {
        let mut st = c.prepare(
            "SELECT s.task_id, s.hop, s.host, s.provider, s.state, s.error, s.updated_at,
                    t.display_name AS task_name, t.source_url AS task_url, t.state AS task_state
             FROM shortlink_chains s JOIN tasks t ON t.id = s.task_id
             WHERE s.task_id IN (SELECT task_id FROM shortlink_chains GROUP BY task_id ORDER BY MAX(updated_at) DESC LIMIT ?1)
             ORDER BY s.task_id, s.hop",
        ).map_err(|e| e.to_string())?;
        let mut map: HashMap<String, Chain> = HashMap::new();
        let mut rows = st.query([limit]).map_err(|e| e.to_string())?;
        while let Some(r) = rows.next().map_err(|e| e.to_string())? {
            let (tid, hop): (String, i64) = (r.get(0).map_err(|e| e.to_string())?, r.get(1).map_err(|e| e.to_string())?);
            let host = r.get::<_, Option<String>>(2).map_err(|e| e.to_string())?.unwrap_or_default();
            let (provider, state, error): (Option<String>, Option<String>, Option<String>) = (
                r.get(3).map_err(|e| e.to_string())?, r.get(4).map_err(|e| e.to_string())?, r.get(5).map_err(|e| e.to_string())?,
            );
            let updated_at = r.get::<_, Option<f64>>(6).map_err(|e| e.to_string())?.unwrap_or(0.0);
            let (tname, turl, tstate): (Option<String>, Option<String>, Option<String>) = (
                r.get(7).map_err(|e| e.to_string())?, r.get(8).map_err(|e| e.to_string())?, r.get(9).map_err(|e| e.to_string())?,
            );
            let failed = error.as_deref().is_some_and(|s| !s.is_empty()) || state.as_deref() == Some("failed");
            let e = map.entry(tid.clone()).or_insert_with(|| Chain {
                task_id: tid, task_name: tname.filter(|s| !s.is_empty()).or(turl), task_state: tstate, updated_at: 0.0, hops: Vec::new(),
            });
            e.updated_at = e.updated_at.max(updated_at);
            e.hops.push((hop, json!({ "hop": hop, "host": host, "provider": provider, "state": state, "error": error, "at": updated_at }), failed));
        }
        let mut list: Vec<Chain> = map.into_values().collect();
        list.sort_by(|a, b| b.updated_at.total_cmp(&a.updated_at));
        Ok(Value::Array(list.into_iter().map(|mut ch| {
            ch.hops.sort_by_key(|(h, _, _)| *h);
            let failed = ch.hops.iter().any(|(_, _, f)| *f);
            let hops: Vec<Value> = ch.hops.into_iter().map(|(_, v, _)| v).collect();
            json!({ "task_id": ch.task_id, "task_name": ch.task_name, "task_state": ch.task_state, "updated_at": ch.updated_at, "hops": hops, "failed": failed })
        }).collect()))
    })
}

fn handle_task_activity_counts(store: &RustTaskStore, params: &Value) -> Result<Value, String> {
    let ids = json_str_list(params.get("ids"), 2000);
    if ids.is_empty() { return Ok(json!({})); }
    let marks = (1..=ids.len()).map(|i| format!("?{i}")).collect::<Vec<_>>().join(",");
    store.with_conn(|c| {
        let mut out: HashMap<String, (i64, i64, i64)> = HashMap::new();
        let sql_c = format!("SELECT task_id, COUNT(*), SUM(CASE WHEN status IN ('failed','expired') THEN 1 ELSE 0 END) FROM captcha_challenges WHERE task_id IN ({marks}) GROUP BY task_id");
        let mut sc = c.prepare(&sql_c).map_err(|e| e.to_string())?;
        let mut rc = sc.query(params_from_iter(ids.iter())).map_err(|e| e.to_string())?;
        while let Some(r) = rc.next().map_err(|e| e.to_string())? {
            let e = out.entry(r.get::<_, String>(0).map_err(|e| e.to_string())?).or_default();
            e.0 += r.get::<_, i64>(1).unwrap_or(0);
            e.1 += r.get::<_, Option<i64>>(2).unwrap_or(None).unwrap_or(0);
        }
        let sql_h = format!("SELECT task_id, COUNT(*) FROM shortlink_chains WHERE task_id IN ({marks}) GROUP BY task_id");
        let mut sh = c.prepare(&sql_h).map_err(|e| e.to_string())?;
        let mut rh = sh.query(params_from_iter(ids.iter())).map_err(|e| e.to_string())?;
        while let Some(r) = rh.next().map_err(|e| e.to_string())? {
            out.entry(r.get::<_, String>(0).map_err(|e| e.to_string())?).or_default().2 += r.get::<_, i64>(1).unwrap_or(0);
        }
        Ok(Value::Object(out.into_iter().map(|(k, (ca, cf, h))| (k, json!({ "captchas": ca, "captchas_failed": cf, "hops": h }))).collect()))
    })
}

fn handle_validate_download_directory(store: &RustTaskStore, params: &Value) -> Value {
    let raw = params.get("directory").and_then(Value::as_str).unwrap_or("").trim();
    let create = params.get("create").and_then(Value::as_bool).unwrap_or(false);
    if raw.is_empty() { return json!({ "valid": false, "error": "directory is empty" }); }
    let expanded = expand_tilde(raw);
    let resolved = resolve_clean(&if expanded.is_absolute() { expanded } else { store.data_dir().join(expanded) });
    let path_str = resolved.to_string_lossy().into_owned();
    if resolved.exists() && !resolved.is_dir() {
        return json!({ "valid": false, "path": path_str, "error": "path is not a directory" });
    }
    if !resolved.exists() {
        if !create {
            let msg = if resolved.parent().is_some_and(Path::exists) { "directory is not writable" } else { "directory and parent do not exist" };
            return json!({ "valid": false, "path": path_str, "error": msg });
        }
        if let Err(err) = std::fs::create_dir_all(&resolved) {
            return json!({ "valid": false, "path": path_str, "error": err.to_string() });
        }
    }
    let final_path = resolve_clean(&resolved);
    let final_str = final_path.to_string_lossy().into_owned();
    if let Err(err) = probe_writable_with_timeout(&final_path) {
        return json!({ "valid": false, "path": final_str, "error": format!("directory is not writable: {err}") });
    }
    json!({ "valid": true, "path": final_str, "free_bytes": win_fs::volume_free_bytes(&final_path) })
}

fn now_secs() -> f64 { SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0) }
fn non_empty_str(val: Option<&Value>) -> Option<&str> { val.and_then(Value::as_str).filter(|s| !s.is_empty()) }
fn json_str_list(val: Option<&Value>, cap: usize) -> Vec<String> {
    val.and_then(Value::as_array).map(|a| a.iter().take(cap).map(|v| v.as_str().map(String::from).unwrap_or_else(|| v.to_string())).collect()).unwrap_or_default()
}
fn captcha_vendor(c: &str) -> &'static str {
    if matches!(c, "turnstile" | "browser_session") { "cloudflare" } else if c.starts_with("recaptcha") { "google" } else if c.starts_with("hcaptcha") { "hcaptcha" } else { "image" }
}
fn captcha_type_label(c: &str) -> String {
    match c {
        "turnstile" => "Cloudflare Turnstile".into(), "browser_session" => "Cloudflare challenge".into(),
        "recaptcha_v2" => "reCAPTCHA v2".into(), "recaptcha_v3" => "reCAPTCHA v3".into(), "recaptcha_audio" => "reCAPTCHA audio".into(),
        "hcaptcha" => "hCaptcha".into(), "hcaptcha_audio" => "hCaptcha audio".into(),
        "image_text" => "Image captcha".into(), "positional_click" => "Click captcha".into(),
        "" => "Captcha".into(), other => other.replace('_', " "),
    }
}
fn solver_label(id: &str) -> Option<String> {
    if id.is_empty() { return None; }
    Some(match id {
        "clearcote" => "Clearcote".into(), "automated_browser" => "Browser solver".into(), "camoufox" => "Camoufox".into(),
        "system_chrome" => "Chrome".into(), "interactive_ui" => "You".into(), "browser_loopback" => "Your browser".into(),
        "twocaptcha" => "2Captcha".into(), "anticaptcha" => "Anti-Captcha".into(), "flaresolverr" => "FlareSolverr".into(),
        "audio_speech" => "Audio solver".into(), "local_ocr" | "ddddocr" => "Local OCR".into(), "darknet_yolo" => "Vision model".into(),
        other => other.replace('_', " ").split_whitespace().map(|w| {
            let mut ch = w.chars();
            match ch.next() { Some(c) => format!("{}{}", c.to_uppercase(), ch.as_str().to_lowercase()), None => String::new() }
        }).collect::<Vec<_>>().join(" "),
    })
}
fn captcha_outcome(status: &str, expires_at: Option<f64>, now: f64) -> &'static str {
    match status.to_ascii_lowercase().as_str() {
        "solved" => "solved", "failed" => "failed", "expired" => "stalled", "skipped" => "skipped", "verifying" => "pending",
        _ if expires_at.is_some_and(|e| e < now) => "stalled", _ => "pending",
    }
}
fn public_url(raw: &str) -> String {
    const BLOCKED: &[&str] = &["token", "access_token", "authorization", "signature", "sig", "password", "secret", "cookie"];
    let Ok(mut parsed) = Url::parse(raw) else { return raw.to_string() };
    parsed.set_fragment(None);
    let kept: Vec<(String, String)> = parsed.query_pairs().filter(|(k, _)| {
        let kl = k.to_ascii_lowercase();
        !BLOCKED.contains(&kl.as_str()) && !["token", "signature", "secret"].iter().any(|m| kl.contains(m))
    }).map(|(k, v)| (k.into_owned(), v.into_owned())).collect();
    if kept.is_empty() { parsed.set_query(None); } else { parsed.query_pairs_mut().clear().extend_pairs(kept); }
    parsed.into()
}
fn expand_tilde(raw: &str) -> PathBuf {
    if raw == "~" || raw.starts_with("~/") || raw.starts_with("~\\") {
        if let Some(home) = std::env::var_os("USERPROFILE").or_else(|| std::env::var_os("HOME")) {
            let rest = raw.trim_start_matches('~').trim_start_matches(['/', '\\']);
            return if rest.is_empty() { PathBuf::from(home) } else { PathBuf::from(home).join(rest) };
        }
    }
    PathBuf::from(raw)
}
fn resolve_clean(path: &Path) -> PathBuf {
    let raw = path.canonicalize().unwrap_or_else(|_| path.to_path_buf());
    #[cfg(windows)]
    {
        let s = raw.to_string_lossy();
        if let Some(rest) = s.strip_prefix(r"\\?\UNC\") { return PathBuf::from(format!(r"\\{rest}")); }
        if let Some(rest) = s.strip_prefix(r"\\?\") { return PathBuf::from(rest); }
    }
    raw
}
fn probe_writable_with_timeout(dir: &Path) -> Result<(), String> {
    let dir_buf = dir.to_path_buf();
    let seq = PROBE_SEQ.fetch_add(1, Ordering::Relaxed);
    let (tx, rx) = mpsc::channel();
    std::thread::spawn(move || {
        let probe = dir_buf.join(format!(".mossdl-{}-{seq}.tmp", std::process::id()));
        let res = OpenOptions::new().create_new(true).write(true).open(&probe)
            .and_then(|mut f| f.write_all(b"MossDL")).map_err(|e| e.to_string());
        let _ = std::fs::remove_file(&probe);
        let _ = tx.send(res);
    });
    match rx.recv_timeout(WRITE_TEST_TIMEOUT) { Ok(res) => res, Err(_) => Ok(()) }
}

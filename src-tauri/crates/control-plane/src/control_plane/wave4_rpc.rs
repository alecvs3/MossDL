//! Wave 4 native Rust control-plane RPCs: bandwidth profiles/admission,
//! notification sink CRUD, routes/VPN defaults, queue CRUD/pause, linkgrabber
//! CRUD/retry, capture batch lookup, history/attempts diagnostics, and storage dirs.
//! Handled natively when schema-v8 store is attached and Python is asleep.

use super::link_text;
use super::store::RustTaskStore;
use super::win_fs;
use rusqlite::{params, params_from_iter, types::Value as SqlVal, types::ValueRef, OptionalExtension, Row};
use serde_json::{json, Map, Value};
use std::collections::HashSet;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};
use url::Url;

const BANDWIDTH_SCOPES: &[&str] = &["global", "queue", "provider", "account", "task"];
const ROUTE_KINDS: &[&str] = &["direct", "http_proxy", "socks5", "system_vpn", "docker_socks5", "wireguard"];

pub fn try_handle(store: &RustTaskStore, method: &str, params: &Value) -> Result<Option<Value>, String> {
    let val = match method {
        // Bandwidth profiles & admission
        "save_bandwidth_profile" => handle_save_bandwidth_profile(store, params)?,
        "delete_bandwidth_profile" => {
            let id = non_empty_str(params.get("id")).ok_or("bandwidth profile id is required")?;
            store.with_conn(|c| c.execute("DELETE FROM bandwidth_profiles WHERE id=?1", [id]).map_err(|e| e.to_string()))?;
            json!({ "deleted": id })
        }
        "set_bandwidth_rate" => {
            let rate = normalize_bandwidth_rate(params.get("rate_bytes_per_second"))?;
            store.set_setting("bandwidth_rate_override", &json!(rate))?;
            json!({ "rate_bytes_per_second": rate })
        }
        "get_effective_bandwidth" => {
            let (rate, scope) = effective_bandwidth_details(store, params)?;
            json!({ "rate_bytes_per_second": rate, "scope": scope, "unit": "bytes_per_second" })
        }
        "bandwidth_admission" => {
            let (rate, scope) = effective_bandwidth_details(store, params)?;
            let paused = store.get_setting("engine_paused")?.and_then(|v| v.as_bool()).unwrap_or(false);
            json!({
                "rate_bytes_per_second": rate, "scope": scope, "unit": "bytes_per_second",
                "paused": paused, "precedence": ["task", "queue", "provider", "account", "global", "unlimited"]
            })
        }

        // Notification sinks CRUD
        "save_notification_sink" => handle_save_notification_sink(store, params)?,

        // Routes / VPN profiles & attempts
        "routes_list" | "route_list" | "list_route_profiles" => {
            let mut rows = store.list_route_profiles()?;
            for row in &mut rows {
                let fixed = row.get("region").and_then(Value::as_str)
                    .filter(|s| s.contains("Â·")).map(|s| s.replace("Â·", "·"));
                if let Some(fixed) = fixed {
                    if let Some(obj) = row.as_object_mut() { obj.insert("region".into(), Value::String(fixed)); }
                }
            }
            Value::Array(rows)
        }
        "route_save" | "save_route_profile" => handle_route_save(store, params)?,
        "vpn_get_default" => {
            let rid = store.get_setting("default_vpn_route")?.and_then(|v| v.as_str().map(String::from)).unwrap_or_default();
            json!({ "default_route_id": rid })
        }
        "vpn_set_default" => {
            let rid = params.get("profile_id").and_then(Value::as_str).unwrap_or("").trim().to_string();
            store.set_setting("default_vpn_route", &Value::String(rid.clone()))?;
            json!({ "default_route_id": rid })
        }
        "list_route_attempts" => {
            let tid = non_empty_str(params.get("task_id")).ok_or("task_id is required")?;
            query_generic_rows(store, "SELECT * FROM route_attempts WHERE task_id=?1 ORDER BY id", &[SqlVal::Text(tid.into())])?
        }

        // Queues CRUD & pause/resume
        "save_queue" => handle_save_queue(store, params)?,
        "delete_queue" => handle_delete_queue(store, params)?,
        "pause_queue" | "resume_queue" => handle_toggle_queue_pause(store, params, method == "pause_queue")?,

        // LinkGrabber CRUD & capture batch lookup
        "linkgrabber_add" => handle_linkgrabber_add(store, params)?,
        "linkgrabber_update" => handle_linkgrabber_update(store, params)?,
        "linkgrabber_bulk_update" => handle_linkgrabber_bulk_update(store, params)?,
        "linkgrabber_bulk_delete" => handle_linkgrabber_bulk_delete(store, params)?,
        "linkgrabber_retry" => handle_linkgrabber_retry(store, params)?,
        "capture_review_get" | "capture_batch_get" => handle_capture_batch_get(store, params)?,

        // Task transitions, attempts, plugin health, DB health & storage dirs
        "task_transitions" => {
            let id = non_empty_str(params.get("id")).ok_or("task id is required")?;
            if store.get_task(id)?.is_none() { return Err("task not found".into()); }
            let limit = params.get("limit").and_then(Value::as_i64).unwrap_or(200).clamp(1, 2000);
            query_generic_rows(
                store,
                "SELECT * FROM task_transitions WHERE task_id=?1 ORDER BY id DESC LIMIT ?2",
                &[SqlVal::Text(id.into()), SqlVal::Integer(limit)],
            )?
        }
        "list_shortlink_chain" => {
            let tid = non_empty_str(params.get("task_id")).ok_or("task_id is required")?;
            query_generic_rows(store, "SELECT * FROM shortlink_chains WHERE task_id=?1 ORDER BY hop", &[SqlVal::Text(tid.into())])?
        }
        "list_provider_attempts" => handle_list_provider_attempts(store, params)?,
        "list_plugin_health" => Value::Array(store.list_plugin_health()?),
        "set_plugin_state" => match handle_set_plugin_state(store, params)? {
            Some(res) => res,
            None => return Ok(None),
        },
        "migration_status" => handle_migration_status(store)?,
        "get_archive_directory" => {
            let dir = store.get_setting("archive_directory")?
                .and_then(|v| v.as_str().filter(|s| !s.is_empty()).map(String::from))
                .unwrap_or_else(|| store.data_dir().join("archives").to_string_lossy().into_owned());
            validate_dir_info(&dir, store.data_dir(), false)
        }
        "set_archive_directory" => handle_set_directory(store, params, "archive_directory", "archives")?,
        "set_download_directory" => handle_set_directory(store, params, "download_directory", "downloads")?,
        _ => return Ok(None),
    };
    Ok(Some(val))
}

fn normalize_bandwidth_rate(val: Option<&Value>) -> Result<i64, String> {
    match val {
        None | Some(Value::Null) => Ok(0),
        Some(Value::Bool(_)) => Err("bandwidth rate must be numeric".into()),
        Some(Value::Number(n)) => {
            if let Some(u) = n.as_u64() { i64::try_from(u).map_err(|_| "bandwidth rate out of range".into()) }
            else if let Some(i) = n.as_i64() {
                if i < 0 { Err("bandwidth rate must be finite and non-negative".into()) } else { Ok(i) }
            } else if let Some(f) = n.as_f64() {
                if !f.is_finite() || f < 0.0 { Err("bandwidth rate must be finite and non-negative".into()) }
                else if f.fract() != 0.0 { Err("bandwidth rate must resolve to whole bytes per second".into()) }
                else { Ok(f as i64) }
            } else { Err("bandwidth rate must be numeric".into()) }
        }
        Some(Value::String(s)) => {
            let t = s.trim();
            if let Ok(i) = t.parse::<i64>() {
                if i < 0 { Err("bandwidth rate must be finite and non-negative".into()) } else { Ok(i) }
            } else if let Ok(f) = t.parse::<f64>() {
                if !f.is_finite() || f < 0.0 { Err("bandwidth rate must be finite and non-negative".into()) }
                else if f.fract() != 0.0 { Err("bandwidth rate must resolve to whole bytes per second".into()) }
                else { Ok(f as i64) }
            } else { Err("bandwidth rate must be numeric".into()) }
        }
        _ => Err("bandwidth rate must be numeric".into()),
    }
}

fn window_matches(window: &Value, minutes: i64) -> bool {
    let (Some(start), Some(end)) = (
        window.get("start_minute").and_then(as_i64_flexible),
        window.get("end_minute").and_then(as_i64_flexible),
    ) else { return false; };
    if start <= end { minutes >= start && minutes < end } else { minutes >= start || minutes < end }
}

fn effective_bandwidth_details(store: &RustTaskStore, params: &Value) -> Result<(i64, &'static str), String> {
    let task_id = non_empty_str(params.get("task_id")).map(str::to_owned);
    let mut queue_id = non_empty_str(params.get("queue_id")).map(str::to_owned);
    let mut provider_id = non_empty_str(params.get("provider_id")).map(str::to_owned);
    let account_id = non_empty_str(params.get("account_id")).map(str::to_owned);
    let mut task_found = false;
    if let Some(ref tid) = task_id {
        if let Some(task) = store.get_task(tid)? {
            task_found = true;
            if queue_id.is_none() { queue_id = task.get("queue_id").and_then(Value::as_str).map(String::from); }
            if provider_id.is_none() { provider_id = task.get("provider").and_then(Value::as_str).map(String::from); }
        }
    }
    let all = store.list_bandwidth_profiles()?;
    let minutes = store.with_conn(|c| {
        c.query_row(
            "SELECT CAST(strftime('%H','now','localtime') AS INTEGER)*60 + CAST(strftime('%M','now','localtime') AS INTEGER)",
            [], |r| r.get::<_, i64>(0),
        ).map_err(|e| e.to_string())
    }).unwrap_or(0);
    let tiers: [(&'static str, Option<&str>); 5] = [
        ("task", if task_found { task_id.as_deref() } else { None }),
        ("queue", queue_id.as_deref()),
        ("provider", provider_id.as_deref()),
        ("account", account_id.as_deref()),
        ("global", None),
    ];
    for (scope, key) in tiers {
        if scope != "global" && key.is_none() { continue; }
        for p in &all {
            if p.get("scope").and_then(Value::as_str) != Some(scope) { continue; }
            if scope != "global" && p.get("scope_key").and_then(Value::as_str) != key { continue; }
            if p.get("enabled").and_then(Value::as_bool) == Some(false) { continue; }
            if let Some(wins) = p.get("windows").and_then(Value::as_array) {
                if !wins.is_empty() && !wins.iter().any(|w| window_matches(w, minutes)) { continue; }
            }
            return Ok((normalize_bandwidth_rate(p.get("rate_bytes_per_second"))?, scope));
        }
    }
    let fallback = store.get_setting("bandwidth_rate_override")?
        .map(|v| normalize_bandwidth_rate(Some(&v))).transpose()?.unwrap_or(0);
    Ok((fallback, "global"))
}

fn handle_save_bandwidth_profile(store: &RustTaskStore, params: &Value) -> Result<Value, String> {
    let id = non_empty_str(params.get("id")).ok_or("bandwidth profile id is required")?;
    let scope = params.get("scope").and_then(Value::as_str).unwrap_or("global").trim().to_ascii_lowercase();
    if !BANDWIDTH_SCOPES.contains(&scope.as_str()) {
        return Err("bandwidth profile scope must be global, queue, provider, account, or task".into());
    }
    let scope_key = params.get("scope_key").and_then(Value::as_str).map(str::trim).filter(|s| !s.is_empty());
    if scope != "global" && scope_key.is_none() {
        return Err(format!("bandwidth profile scope {scope} requires scope_key"));
    }
    let rate = normalize_bandwidth_rate(params.get("rate_bytes_per_second"))?;
    let name = non_empty_str(params.get("name")).unwrap_or(id);
    let windows_json = serde_json::to_string(params.get("windows").unwrap_or(&json!([]))).map_err(|e| e.to_string())?;
    let enabled = i64::from(params.get("enabled").and_then(Value::as_bool).unwrap_or(true));
    store.with_conn(|c| {
        c.execute(
            "INSERT INTO bandwidth_profiles(id,name,scope,scope_key,rate_bytes_per_second,windows_json,enabled,updated_at)
             VALUES (?1,?2,?3,?4,?5,?6,?7,?8)
             ON CONFLICT(id) DO UPDATE SET name=excluded.name,scope=excluded.scope,scope_key=excluded.scope_key,
             rate_bytes_per_second=excluded.rate_bytes_per_second,windows_json=excluded.windows_json,
             enabled=excluded.enabled,updated_at=excluded.updated_at",
            params![id, name, scope, scope_key, rate, windows_json, enabled, now_secs()],
        ).map_err(|e| e.to_string())?;
        Ok(())
    })?;
    let (eff_rate, eff_scope) = effective_bandwidth_details(store, &json!({}))?;
    let payload = json!({ "profile_id": id, "effective_rate": eff_rate, "scope": eff_scope, "unit": "bytes_per_second" }).to_string();
    let _ = store.with_conn(|c| {
        c.execute("INSERT INTO event_outbox(event_type,task_id,payload_json,created_at) VALUES ('BandwidthPolicyChanged',NULL,?1,?2)", params![payload, now_secs()])
            .map_err(|e| e.to_string())
    });
    store.list_bandwidth_profiles()?.into_iter()
        .find(|r| r.get("id").and_then(Value::as_str) == Some(id))
        .ok_or_else(|| "saved bandwidth profile not found".into())
}

fn handle_save_notification_sink(store: &RustTaskStore, params: &Value) -> Result<Value, String> {
    let id = non_empty_str(params.get("id"));
    let kind = non_empty_str(params.get("kind")).filter(|k| matches!(*k, "webhook" | "desktop"));
    let endpoint = non_empty_str(params.get("endpoint"));
    let (Some(id), Some(kind), Some(endpoint)) = (id, kind, endpoint) else {
        return Err("sink id, kind, and endpoint are required".into());
    };
    let cred_ref = params.get("credential_ref").and_then(Value::as_str);
    let enabled = i64::from(params.get("enabled").and_then(Value::as_bool).unwrap_or(true));
    let ev_json = serde_json::to_string(params.get("event_types").unwrap_or(&json!([]))).map_err(|e| e.to_string())?;
    store.with_conn(|c| {
        c.execute(
            "INSERT INTO notification_sinks(id,kind,endpoint,credential_ref,enabled,event_types_json,updated_at)
             VALUES (?1,?2,?3,?4,?5,?6,?7)
             ON CONFLICT(id) DO UPDATE SET kind=excluded.kind,endpoint=excluded.endpoint,
             credential_ref=excluded.credential_ref,enabled=excluded.enabled,
             event_types_json=excluded.event_types_json,updated_at=excluded.updated_at",
            params![id, kind, endpoint, cred_ref, enabled, ev_json, now_secs()],
        ).map_err(|e| e.to_string())?;
        Ok(())
    })?;
    store.list_notification_sinks()?.into_iter()
        .find(|r| r.get("id").and_then(Value::as_str) == Some(id))
        .ok_or_else(|| "saved notification sink not found".into())
}

/// A route as it is saved, or what is wrong with it.
pub(super) fn check_route(params: &Value) -> Result<Value, String> {
    let id = params.get("id").and_then(Value::as_str).map(str::trim).unwrap_or("");
    if id.is_empty() { return Err("route profile id is required".into()); }
    let kind = params.get("kind").and_then(Value::as_str).unwrap_or("direct").trim().to_ascii_lowercase();
    if !ROUTE_KINDS.contains(&kind.as_str()) { return Err(format!("unsupported route kind: {kind}")); }
    let endpoint = params.get("endpoint").and_then(Value::as_str).filter(|s| !s.is_empty()).map(str::to_owned);
    if matches!(kind.as_str(), "http_proxy" | "socks5" | "docker_socks5") {
        let ep = endpoint.as_deref().ok_or("proxy route requires an endpoint")?;
        let expected = if kind == "http_proxy" { "http" } else { "socks5" };
        let parsed = Url::parse(ep).map_err(|_| format!("endpoint must be a {expected}://host:port URL"))?;
        if parsed.scheme() != expected || parsed.host_str().is_none() || parsed.port().is_none() {
            return Err(format!("endpoint must be a {expected}://host:port URL"));
        }
        if !parsed.username().is_empty() || parsed.password().is_some() {
            return Err("route credentials must use credential_ref, not endpoint userinfo".into());
        }
    }
    let tunnel = params.get("tunnel").and_then(Value::as_str).map(str::to_owned);
    if let Some(ref t) = tunnel {
        if kind != "wireguard" || !matches!(t.as_str(), "core" | "system") {
            return Err("tunnel is 'core' or 'system', and only for WireGuard routes".into());
        }
    }
    let credential_ref = params.get("credential_ref").and_then(Value::as_str).map(str::to_owned);
    let region = params.get("region").and_then(Value::as_str).map(str::to_owned);
    let healthcheck_url = params.get("healthcheck_url").and_then(Value::as_str).map(str::to_owned);
    let enabled = params.get("enabled").and_then(Value::as_bool).unwrap_or(true);
    let peer_public_key = params.get("peer_public_key").and_then(Value::as_str).map(str::to_owned);
    Ok(json!({
        "id": id, "kind": kind, "endpoint": endpoint, "credential_ref": credential_ref,
        "region": region, "healthcheck_url": healthcheck_url, "enabled": enabled,
        "tunnel": tunnel, "peer_public_key": peer_public_key,
    }))
}

pub(super) fn handle_route_save(store: &RustTaskStore, params: &Value) -> Result<Value, String> {
    let saved = check_route(params)?;
    let text = |key: &str| saved[key].as_str();
    let cfg_json = saved.to_string();
    store.with_conn(|c| {
        c.execute(
            "INSERT INTO route_profiles(id,kind,endpoint,credential_ref,region,healthcheck_url,enabled,config_json)
             VALUES (?1,?2,?3,?4,?5,?6,?7,?8)
             ON CONFLICT(id) DO UPDATE SET kind=excluded.kind,endpoint=excluded.endpoint,
             credential_ref=excluded.credential_ref,region=excluded.region,
             healthcheck_url=excluded.healthcheck_url,enabled=excluded.enabled,config_json=excluded.config_json",
            params![text("id"), text("kind"), text("endpoint"), text("credential_ref"), text("region"), text("healthcheck_url"),
                i64::from(saved["enabled"] == true), cfg_json],
        ).map_err(|e| e.to_string())?;
        Ok(())
    })?;
    Ok(saved)
}

fn handle_save_queue(store: &RustTaskStore, params: &Value) -> Result<Value, String> {
    let id = non_empty_str(params.get("id")).ok_or("queue id is required")?;
    let name = non_empty_str(params.get("name")).unwrap_or(id);
    let enabled = i64::from(params.get("enabled").and_then(Value::as_bool).unwrap_or(true));
    let paused = i64::from(params.get("paused").and_then(Value::as_bool).unwrap_or(false));
    let max_active = params.get("max_active").and_then(as_i64_flexible);
    let start_hour = params.get("start_hour").and_then(as_i64_flexible);
    let end_hour = params.get("end_hour").and_then(as_i64_flexible);
    let now = now_secs();
    let created = params.get("created_at").and_then(Value::as_f64).unwrap_or(now);
    store.with_conn(|c| {
        c.execute(
            "INSERT INTO queues(id,name,enabled,paused,max_active,start_hour,end_hour,created_at,updated_at)
             VALUES (?1,?2,?3,?4,?5,?6,?7,?8,?9)
             ON CONFLICT(id) DO UPDATE SET name=excluded.name,enabled=excluded.enabled,paused=excluded.paused,
             max_active=excluded.max_active,start_hour=excluded.start_hour,end_hour=excluded.end_hour,
             updated_at=excluded.updated_at",
            params![id, name, enabled, paused, max_active, start_hour, end_hour, created, now],
        ).map_err(|e| e.to_string())?;
        Ok(())
    })?;
    get_queue_row(store, id)?.ok_or_else(|| "queue not found".into())
}

fn handle_delete_queue(store: &RustTaskStore, params: &Value) -> Result<Value, String> {
    let id = non_empty_str(params.get("id")).ok_or("queue id is required")?;
    if id == "default" { return Err("the default queue cannot be deleted".into()); }
    store.with_conn(|c| {
        c.execute("UPDATE tasks SET queue_id='default' WHERE queue_id=?1", [id]).map_err(|e| e.to_string())?;
        c.execute("DELETE FROM queues WHERE id=?1", [id]).map_err(|e| e.to_string())?;
        Ok(())
    })?;
    Ok(json!({ "deleted": id }))
}

fn handle_toggle_queue_pause(store: &RustTaskStore, params: &Value, pause: bool) -> Result<Value, String> {
    let id = non_empty_str(params.get("id")).ok_or("queue id is required")?;
    let changed = store.with_conn(|c| {
        c.execute("UPDATE queues SET paused=?1, updated_at=?2 WHERE id=?3", params![i64::from(pause), now_secs(), id])
            .map_err(|e| e.to_string())
    })?;
    if changed == 0 { return Err("queue not found".into()); }
    get_queue_row(store, id)?.ok_or_else(|| "queue not found".into())
}

fn get_queue_row(store: &RustTaskStore, id: &str) -> Result<Option<Value>, String> {
    store.with_conn(|c| {
        c.query_row(
            "SELECT id,name,enabled,paused,max_active,start_hour,end_hour,created_at,updated_at FROM queues WHERE id=?1",
            [id],
            |r| Ok(json!({
                "id": r.get::<_, String>(0)?, "name": r.get::<_, String>(1)?,
                "enabled": r.get::<_, i64>(2)? != 0, "paused": r.get::<_, i64>(3)? != 0,
                "max_active": r.get::<_, Option<i64>>(4)?, "start_hour": r.get::<_, Option<i64>>(5)?,
                "end_hour": r.get::<_, Option<i64>>(6)?, "created_at": r.get::<_, f64>(7)?,
                "updated_at": r.get::<_, f64>(8)?,
            })),
        ).optional().map_err(|e| e.to_string())
    })
}

fn handle_linkgrabber_add(store: &RustTaskStore, params: &Value) -> Result<Value, String> {
    let mut urls = link_text::extract(params["text"].as_str().unwrap_or(""));
    if urls.is_empty() {
        urls.extend(link_text::normalize(params["url"].as_str().unwrap_or("")));
    }
    let source = non_empty_str(params.get("source")).unwrap_or("manual");
    save_links(store, &urls, source, params["source_context"].as_str()).map(Value::Array)
}

/// Put links in the list, or refresh those already there. Returns their rows.
pub(super) fn save_links(store: &RustTaskStore, urls: &[String], source: &str, context: Option<&str>) -> Result<Vec<Value>, String> {
    if urls.is_empty() { return Ok(Vec::new()); }
    let now = now_secs();
    store.with_conn(|c| {
        for norm in urls {
            c.execute(
                "INSERT INTO link_grabber(id,url,normalized_url,source,source_context,state,provider_id,title,error,selected,created_at,updated_at)
                 VALUES (?1,?2,?2,?3,?4,'pending',NULL,NULL,NULL,0,?5,?5)
                 ON CONFLICT(normalized_url) DO UPDATE SET source=excluded.source,
                 source_context=excluded.source_context,title=COALESCE(excluded.title,link_grabber.title),
                 updated_at=excluded.updated_at",
                params![new_uuid_v4()?, norm, source, context, now],
            ).map_err(|e| e.to_string())?;
        }
        Ok(())
    })?;
    store.bump_links_rev();
    let all = store.list_links()?;
    Ok(urls.iter().filter_map(|norm| all.iter().find(|r| r["normalized_url"].as_str() == Some(norm)).cloned()).collect())
}

fn handle_linkgrabber_update(store: &RustTaskStore, params: &Value) -> Result<Value, String> {
    let id = non_empty_str(params.get("id")).ok_or("link id is required")?;
    let (sets, mut vals) = build_link_update_sets(params);
    if !sets.is_empty() {
        vals.push(SqlVal::Real(now_secs()));
        let ts_i = vals.len();
        vals.push(SqlVal::Text(id.to_owned()));
        let id_i = vals.len();
        let sql = format!("UPDATE link_grabber SET {},updated_at=?{ts_i} WHERE id=?{id_i}", sets.join(", "));
        store.with_conn(|c| c.execute(&sql, params_from_iter(vals.iter())).map_err(|e| e.to_string()))?;
        store.bump_links_rev();
    }
    store.list_links()?.into_iter()
        .find(|r| r.get("id").and_then(Value::as_str) == Some(id))
        .ok_or_else(|| "link not found".into())
}

fn handle_linkgrabber_bulk_update(store: &RustTaskStore, params: &Value) -> Result<Value, String> {
    let ids = json_str_list(params.get("ids"));
    let (sets, mut vals) = build_link_update_sets(params);
    if sets.is_empty() || ids.is_empty() { return Ok(json!({ "updated": 0, "ids": ids })); }
    vals.push(SqlVal::Real(now_secs()));
    let ts_i = vals.len();
    let start_i = vals.len() + 1;
    for id in &ids { vals.push(SqlVal::Text(id.clone())); }
    let marks = (start_i..=vals.len()).map(|i| format!("?{i}")).collect::<Vec<_>>().join(",");
    let sql = format!("UPDATE link_grabber SET {},updated_at=?{ts_i} WHERE id IN ({marks})", sets.join(", "));
    let changed = store.with_conn(|c| c.execute(&sql, params_from_iter(vals.iter())).map_err(|e| e.to_string()))?;
    if changed > 0 { store.bump_links_rev(); }
    Ok(json!({ "updated": changed, "ids": ids }))
}

fn handle_linkgrabber_bulk_delete(store: &RustTaskStore, params: &Value) -> Result<Value, String> {
    let ids = json_str_list(params.get("ids"));
    if !ids.is_empty() {
        store.with_conn(|c| {
            for id in &ids { c.execute("DELETE FROM link_grabber WHERE id=?1", [id]).map_err(|e| e.to_string())?; }
            Ok(())
        })?;
        store.bump_links_rev();
    }
    Ok(json!({ "deleted": ids.len() }))
}

fn handle_linkgrabber_retry(store: &RustTaskStore, params: &Value) -> Result<Value, String> {
    let state_filter = non_empty_str(params.get("state"));
    let id_filter: HashSet<String> = json_str_list(params.get("ids")).into_iter().collect();
    let targets: Vec<String> = store.list_links()?.into_iter()
        .filter(|r| state_filter.is_none_or(|st| r.get("state").and_then(Value::as_str) == Some(st)))
        .filter(|r| id_filter.is_empty() || r.get("id").and_then(Value::as_str).is_some_and(|id| id_filter.contains(id)))
        .filter(|r| matches!(r.get("state").and_then(Value::as_str), Some("failed" | "ignored")))
        .filter_map(|r| r.get("id").and_then(Value::as_str).map(String::from))
        .collect();
    if !targets.is_empty() {
        let now = now_secs();
        store.with_conn(|c| {
            for id in &targets {
                c.execute("UPDATE link_grabber SET state='pending',error=NULL,updated_at=?1 WHERE id=?2", params![now, id])
                    .map_err(|e| e.to_string())?;
            }
            Ok(())
        })?;
        store.bump_links_rev();
    }
    Ok(json!({ "retried": targets.len() }))
}

fn build_link_update_sets(params: &Value) -> (Vec<String>, Vec<SqlVal>) {
    let (mut sets, mut vals) = (Vec::new(), Vec::new());
    for key in ["state", "selected", "title", "error"] {
        let Some(v) = params.get(key) else { continue; };
        let sql_v = match key {
            "selected" => SqlVal::Integer(i64::from(v.as_bool().unwrap_or(false))),
            _ => match v {
                Value::Null => SqlVal::Null,
                Value::String(s) => SqlVal::Text(s.clone()),
                other => SqlVal::Text(other.to_string()),
            },
        };
        vals.push(sql_v);
        sets.push(format!("{key}=?{}", vals.len()));
    }
    (sets, vals)
}

fn handle_capture_batch_get(store: &RustTaskStore, params: &Value) -> Result<Value, String> {
    let (batch_id, request_id) = (non_empty_str(params.get("batch_id")), non_empty_str(params.get("request_id")));
    let (col, key) = match (batch_id, request_id) {
        (Some(b), _) => ("batch_id", b),
        (None, Some(r)) => ("request_id", r),
        (None, None) => return Err("batch_id or request_id is required".into()),
    };
    let sql = format!(
        "SELECT batch_id,request_id,protocol_version,extension_origin,page_origin,page_url,session_ref,candidates_json,state,acknowledged,imported_task_ids_json,created_at,updated_at
         FROM capture_batches WHERE {col}=?1"
    );
    store.with_conn(|c| {
        c.query_row(&sql, [key], |r| Ok(json!({
            "batch_id": r.get::<_, String>(0)?, "request_id": r.get::<_, String>(1)?,
            "protocol_version": r.get::<_, String>(2)?, "extension_origin": r.get::<_, String>(3)?,
            "page_origin": r.get::<_, String>(4)?, "page_url": r.get::<_, Option<String>>(5)?,
            "session_ref": r.get::<_, Option<String>>(6)?,
            "candidates": parse_json_or(&r.get::<_, String>(7)?, json!([])),
            "state": r.get::<_, String>(8)?, "acknowledged": r.get::<_, i64>(9)? != 0,
            "imported_task_ids": parse_json_or(&r.get::<_, String>(10)?, json!([])),
            "created_at": r.get::<_, f64>(11)?, "updated_at": r.get::<_, f64>(12)?,
        }))).optional().map_err(|e| e.to_string())
    })?.ok_or_else(|| "capture batch not found".into())
}

fn handle_list_provider_attempts(store: &RustTaskStore, params: &Value) -> Result<Value, String> {
    let tid = non_empty_str(params.get("task_id")).ok_or("task_id is required")?;
    if let Some(fp) = non_empty_str(params.get("source_fingerprint")) {
        query_generic_rows(store, "SELECT * FROM provider_attempts WHERE task_id=?1 AND source_fingerprint=?2", &[SqlVal::Text(tid.into()), SqlVal::Text(fp.into())])
    } else {
        query_generic_rows(store, "SELECT * FROM provider_attempts WHERE task_id=?1", &[SqlVal::Text(tid.into())])
    }
}

fn handle_set_plugin_state(store: &RustTaskStore, params: &Value) -> Result<Option<Value>, String> {
    let pid = non_empty_str(params.get("plugin_id")).ok_or("plugin_id is required")?;
    let enabled_in = params.get("enabled").and_then(Value::as_bool);
    let quarantined_in = params.get("quarantined").and_then(Value::as_bool);
    store.with_conn(|c| {
        let existing: Option<(String, i64, i64, i64, Option<String>)> = c.query_row(
            "SELECT COALESCE(version,''), enabled, quarantined, failure_count, last_error FROM plugin_health WHERE plugin_id=?1",
            [pid], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?)),
        ).optional().map_err(|e| e.to_string())?;
        let Some((version, cur_en, cur_q, mut failures, mut last_err)) = existing else { return Ok(None); };
        let new_en = enabled_in.unwrap_or(cur_en != 0);
        let new_q = quarantined_in.unwrap_or(cur_q != 0);
        if quarantined_in == Some(false) { failures = 0; last_err = None; }
        let now = now_secs();
        c.execute(
            "UPDATE plugin_health SET enabled=?1, quarantined=?2, failure_count=?3, last_error=?4, updated_at=?5 WHERE plugin_id=?6",
            params![i64::from(new_en), i64::from(new_q), failures, last_err, now, pid],
        ).map_err(|e| e.to_string())?;
        Ok(Some(json!({
            "plugin_id": pid, "version": version, "enabled": new_en, "quarantined": new_q,
            "failure_count": failures, "last_error": last_err, "updated_at": now,
        })))
    })
}

fn handle_migration_status(store: &RustTaskStore) -> Result<Value, String> {
    store.with_conn(|c| {
        let version: i64 = c.query_row("PRAGMA user_version", [], |r| r.get(0)).map_err(|e| e.to_string())?;
        let mut st = c.prepare("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name").map_err(|e| e.to_string())?;
        let tables: Vec<String> = st.query_map([], |r| r.get(0)).map_err(|e| e.to_string())?
            .collect::<Result<Vec<_>, _>>().map_err(|e| e.to_string())?;
        Ok(json!({ "version": version, "tables": tables }))
    })
}

fn handle_set_directory(store: &RustTaskStore, params: &Value, setting_key: &str, fallback_sub: &str) -> Result<Value, String> {
    let raw = non_empty_str(params.get("directory")).unwrap_or(fallback_sub);
    let info = validate_dir_info(raw, store.data_dir(), true);
    if info.get("valid").and_then(Value::as_bool) != Some(true) {
        return Err(info.get("error").and_then(Value::as_str).unwrap_or("invalid directory").to_string());
    }
    store.set_setting(setting_key, &Value::String(info["path"].as_str().unwrap_or(raw).to_string()))?;
    Ok(info)
}

fn query_generic_rows(store: &RustTaskStore, sql: &str, args: &[SqlVal]) -> Result<Value, String> {
    store.with_conn(|c| {
        let mut st = c.prepare(sql).map_err(|e| e.to_string())?;
        let cols: Vec<String> = st.column_names().into_iter().map(str::to_string).collect();
        let rows = st.query_map(params_from_iter(args.iter()), |r| row_to_object(r, &cols)).map_err(|e| e.to_string())?;
        Ok(Value::Array(rows.collect::<Result<Vec<_>, _>>().map_err(|e| e.to_string())?))
    })
}

fn row_to_object(row: &Row<'_>, cols: &[String]) -> rusqlite::Result<Value> {
    let mut map = Map::with_capacity(cols.len());
    for (idx, name) in cols.iter().enumerate() {
        let val = match row.get_ref(idx)? {
            ValueRef::Null => Value::Null,
            ValueRef::Integer(i) => json!(i),
            ValueRef::Real(f) => json!(f),
            ValueRef::Text(t) => Value::String(String::from_utf8_lossy(t).into_owned()),
            ValueRef::Blob(b) => json!(b),
        };
        map.insert(name.clone(), val);
    }
    Ok(Value::Object(map))
}

fn validate_dir_info(raw: &str, base: &Path, create: bool) -> Value {
    let trimmed = raw.trim();
    if trimmed.is_empty() { return json!({ "valid": false, "error": "directory is empty" }); }
    let expanded = if trimmed == "~" || trimmed.starts_with("~/") || trimmed.starts_with("~\\") {
        std::env::var_os("USERPROFILE").or_else(|| std::env::var_os("HOME")).map(|h| {
            let rest = trimmed.trim_start_matches('~').trim_start_matches(['/', '\\']);
            if rest.is_empty() { PathBuf::from(h) } else { PathBuf::from(h).join(rest) }
        }).unwrap_or_else(|| PathBuf::from(trimmed))
    } else { PathBuf::from(trimmed) };
    let candidate = if expanded.is_absolute() { expanded } else { base.join(expanded) };
    let resolved = strip_unc_prefix(candidate.canonicalize().unwrap_or(candidate));
    let pstr = resolved.to_string_lossy().into_owned();
    if resolved.exists() && !resolved.is_dir() {
        return json!({ "valid": false, "path": pstr, "error": "path is not a directory" });
    }
    if !resolved.exists() {
        if !create && !resolved.parent().is_some_and(Path::exists) {
            return json!({ "valid": false, "path": pstr, "error": "directory and parent do not exist" });
        }
        if create {
            if let Err(e) = std::fs::create_dir_all(&resolved) {
                return json!({ "valid": false, "path": pstr, "error": e.to_string() });
            }
        }
    }
    let final_path = strip_unc_prefix(resolved.canonicalize().unwrap_or(resolved));
    let final_str = final_path.to_string_lossy().into_owned();
    let target = if final_path.exists() { final_path.as_path() } else { final_path.parent().unwrap_or(&final_path) };
    if !std::fs::metadata(target).map(|m| !m.permissions().readonly()).unwrap_or(false) {
        return json!({ "valid": false, "path": final_str, "error": "directory is not writable" });
    }
    json!({ "valid": true, "path": final_str, "free_bytes": win_fs::volume_free_bytes(&final_path) })
}

/// Windows' long form (`\\?\C:\..`) as people and other programs write the path.
pub(super) fn strip_unc_prefix(path: PathBuf) -> PathBuf {
    #[cfg(windows)]
    {
        let s = path.to_string_lossy();
        if let Some(rest) = s.strip_prefix(r"\\?\UNC\") { return PathBuf::from(format!(r"\\{rest}")); }
        if let Some(rest) = s.strip_prefix(r"\\?\") { return PathBuf::from(rest); }
    }
    path
}

pub(crate) fn new_uuid_v4() -> Result<String, String> {
    let mut b = [0u8; 16];
    getrandom::fill(&mut b).map_err(|e| format!("rng failed: {e}"))?;
    b[6] = (b[6] & 0x0f) | 0x40;
    b[8] = (b[8] & 0x3f) | 0x80;
    Ok(format!(
        "{:02x}{:02x}{:02x}{:02x}-{:02x}{:02x}-{:02x}{:02x}-{:02x}{:02x}-{:02x}{:02x}{:02x}{:02x}{:02x}{:02x}",
        b[0], b[1], b[2], b[3], b[4], b[5], b[6], b[7], b[8], b[9], b[10], b[11], b[12], b[13], b[14], b[15]
    ))
}

pub(crate) fn now_secs() -> f64 { SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0) }
fn non_empty_str(val: Option<&Value>) -> Option<&str> { val.and_then(Value::as_str).filter(|s| !s.trim().is_empty()) }
fn as_i64_flexible(v: &Value) -> Option<i64> { v.as_i64().or_else(|| v.as_str().and_then(|s| s.trim().parse().ok())) }
fn parse_json_or(raw: &str, fallback: Value) -> Value {
    if raw.trim().is_empty() { fallback } else { serde_json::from_str(raw).unwrap_or(fallback) }
}
fn json_str_list(val: Option<&Value>) -> Vec<String> {
    val.and_then(Value::as_array).map(|a| a.iter().map(|v| v.as_str().map(String::from).unwrap_or_else(|| v.to_string())).collect()).unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    static SEQ: AtomicU64 = AtomicU64::new(1);

    fn temp_store(label: &str) -> (PathBuf, RustTaskStore) {
        let dir = std::env::temp_dir().join(format!("mossdl_wave4_{label}_{}_{}", std::process::id(), SEQ.fetch_add(1, Ordering::Relaxed)));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let store = RustTaskStore::open_or_bootstrap(&dir.join("downloads.sqlite3")).expect("v8 bootstrap");
        (dir, store)
    }

    #[test]
    fn bandwidth_profiles_rate_and_admission_precedence() {
        let (dir, store) = temp_store("bw");
        assert!(try_handle(&store, "save_bandwidth_profile", &json!({"id":"p1","scope":"bogus"})).is_err());
        assert!(try_handle(&store, "save_bandwidth_profile", &json!({"id":"p1","scope":"queue"})).is_err());
        assert!(try_handle(&store, "set_bandwidth_rate", &json!({"rate_bytes_per_second":-1})).is_err());
        assert!(try_handle(&store, "set_bandwidth_rate", &json!({"rate_bytes_per_second":true})).is_err());

        let r = try_handle(&store, "set_bandwidth_rate", &json!({"rate_bytes_per_second": 1_000_000})).unwrap().unwrap();
        assert_eq!(r["rate_bytes_per_second"], 1_000_000);
        let eff0 = try_handle(&store, "get_effective_bandwidth", &json!({})).unwrap().unwrap();
        assert_eq!(eff0["rate_bytes_per_second"], 1_000_000);
        assert_eq!(eff0["scope"], "global");

        let saved_g = try_handle(&store, "save_bandwidth_profile", &json!({
            "id": "bw-global", "name": "Global Cap", "scope": "global", "rate_bytes_per_second": 5_000_000
        })).unwrap().unwrap();
        assert_eq!(saved_g["id"], "bw-global");
        assert_eq!(saved_g["enabled"], true);

        let _ = try_handle(&store, "save_bandwidth_profile", &json!({
            "id": "bw-q1", "scope": "queue", "scope_key": "fast", "rate_bytes_per_second": 2_500_000
        })).unwrap().unwrap();
        let adm = try_handle(&store, "bandwidth_admission", &json!({"queue_id": "fast"})).unwrap().unwrap();
        assert_eq!(adm["rate_bytes_per_second"], 2_500_000);
        assert_eq!(adm["scope"], "queue");
        assert_eq!(adm["paused"], false);

        assert_eq!(try_handle(&store, "delete_bandwidth_profile", &json!({"id": "bw-q1"})).unwrap().unwrap()["deleted"], "bw-q1");
        let adm2 = try_handle(&store, "bandwidth_admission", &json!({"queue_id": "fast"})).unwrap().unwrap();
        assert_eq!(adm2["rate_bytes_per_second"], 5_000_000);
        assert_eq!(adm2["scope"], "global");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn notification_sink_and_routes_crud_with_validation() {
        let (dir, store) = temp_store("sinks_routes");
        assert!(try_handle(&store, "save_notification_sink", &json!({"id":"s1","kind":"sms","endpoint":"x"})).is_err());
        let sink = try_handle(&store, "save_notification_sink", &json!({
            "id": "s1", "kind": "webhook", "endpoint": "https://hooks.example.com/notify?secret=1", "event_types": ["TaskCompleted"]
        })).unwrap().unwrap();
        assert_eq!(sink["id"], "s1");
        assert_eq!(sink["enabled"], true);
        assert_eq!(sink["event_types"], json!(["TaskCompleted"]));
        assert_eq!(sink["endpoint"], "https://hooks.example.com/notify");

        assert!(try_handle(&store, "route_save", &json!({"id":"p1","kind":"http_proxy","endpoint":"http://user:pass@127.0.0.1:8080"})).is_err());
        assert!(try_handle(&store, "route_save", &json!({"id":"p1","kind":"socks5","endpoint":"http://127.0.0.1:1080"})).is_err());
        assert!(try_handle(&store, "route_save", &json!({"id":"p1","kind":"direct","tunnel":"core"})).is_err());

        let saved_r = try_handle(&store, "route_save", &json!({
            "id": "proxy-1", "kind": "socks5", "endpoint": "socks5://127.0.0.1:1080", "region": "DE Â· Berlin"
        })).unwrap().unwrap();
        assert_eq!(saved_r["id"], "proxy-1");
        let arr = try_handle(&store, "routes_list", &json!({})).unwrap().unwrap();
        assert!(arr.as_array().unwrap().iter().any(|r| r["id"] == "direct"));
        assert!(arr.as_array().unwrap().iter().any(|r| r["id"] == "proxy-1" && r["region"] == "DE · Berlin"));

        assert_eq!(try_handle(&store, "vpn_get_default", &json!({})).unwrap().unwrap()["default_route_id"], "");
        assert_eq!(try_handle(&store, "vpn_set_default", &json!({"profile_id": " proxy-1 "})).unwrap().unwrap()["default_route_id"], "proxy-1");
        assert_eq!(try_handle(&store, "vpn_get_default", &json!({})).unwrap().unwrap()["default_route_id"], "proxy-1");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn queues_crud_and_pause_resume() {
        let (dir, store) = temp_store("queues");
        let q = try_handle(&store, "save_queue", &json!({"id": "night", "name": "Night Queue", "max_active": 2, "start_hour": 1, "end_hour": 6})).unwrap().unwrap();
        assert_eq!(q["id"], "night");
        assert_eq!(q["paused"], false);
        assert_eq!(try_handle(&store, "pause_queue", &json!({"id": "night"})).unwrap().unwrap()["paused"], true);
        assert_eq!(try_handle(&store, "resume_queue", &json!({"id": "night"})).unwrap().unwrap()["paused"], false);
        assert!(try_handle(&store, "delete_queue", &json!({"id": "default"})).is_err());

        store.with_conn(|c| {
            c.execute("INSERT INTO tasks(id,source_url,destination,state,queue_id) VALUES('t1','https://e.test/a.bin','/tmp','queued','night')", [])
                .map_err(|e| e.to_string())
        }).unwrap();
        assert_eq!(try_handle(&store, "delete_queue", &json!({"id": "night"})).unwrap().unwrap()["deleted"], "night");
        assert_eq!(store.get_task("t1").unwrap().unwrap()["queue_id"], "default");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn linkgrabber_crud_retry_and_capture_batch_get() {
        let (dir, store) = temp_store("links");
        let added = try_handle(&store, "linkgrabber_add", &json!({
            "text": "check https://cdn.example.com/a.zip?utm_source=x&id=1 and https://cdn.example.com/b.iso",
            "source": "manual"
        })).unwrap().unwrap();
        let arr = added.as_array().unwrap();
        assert_eq!(arr.len(), 2);
        assert_eq!(arr[0]["normalized_url"], "https://cdn.example.com/a.zip?id=1");
        let id1 = arr[0]["id"].as_str().unwrap().to_string();
        let id2 = arr[1]["id"].as_str().unwrap().to_string();

        let bare = try_handle(&store, "linkgrabber_add", &json!({"text": "example.com/file.zip"})).unwrap().unwrap();
        assert_eq!(bare[0]["url"], "https://example.com/file.zip");
        try_handle(&store, "linkgrabber_bulk_delete", &json!({"ids": [bare[0]["id"]]})).unwrap();

        let upd = try_handle(&store, "linkgrabber_update", &json!({"id": id1, "state": "failed", "error": "timeout", "selected": true})).unwrap().unwrap();
        assert_eq!(upd["state"], "failed");
        assert_eq!(upd["selected"], true);
        assert_eq!(try_handle(&store, "linkgrabber_bulk_update", &json!({"ids": [&id1, &id2], "selected": true})).unwrap().unwrap()["updated"], 2);
        assert_eq!(try_handle(&store, "linkgrabber_retry", &json!({"ids": [&id1, &id2]})).unwrap().unwrap()["retried"], 1);
        assert_eq!(try_handle(&store, "linkgrabber_bulk_delete", &json!({"ids": [&id1, &id2]})).unwrap().unwrap()["deleted"], 2);
        assert!(store.list_links().unwrap().is_empty());

        store.with_conn(|c| {
            c.execute(
                "INSERT INTO capture_batches(batch_id,request_id,protocol_version,extension_origin,page_origin,page_url,candidates_json,state,acknowledged,imported_task_ids_json,created_at,updated_at)
                 VALUES('b1','req-1','1','chrome-extension://x','https://site.test','https://site.test/dl','[{\"url\":\"https://site.test/f.zip\"}]','pending',0,'[]',1.0,2.0)",
                [],
            ).map_err(|e| e.to_string())
        }).unwrap();
        let b = try_handle(&store, "capture_review_get", &json!({"request_id": "req-1"})).unwrap().unwrap();
        assert_eq!(b["batch_id"], "b1");
        assert_eq!(b["candidates"].as_array().unwrap().len(), 1);
        assert!(try_handle(&store, "capture_batch_get", &json!({"batch_id": "missing"})).is_err());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn transitions_attempts_plugins_migration_and_dirs() {
        let (dir, store) = temp_store("diag");
        store.with_conn(|c| {
            c.execute("INSERT INTO tasks(id,source_url,destination,display_name,state) VALUES('t1','https://e.test/f.zip','/tmp','f.zip','completed')", []).map_err(|e| e.to_string())?;
            c.execute("INSERT INTO task_transitions(task_id,revision,from_state,to_state,event_type,reason,created_at) VALUES('t1',1,'queued','retrying','TaskRetrying','429',110.0)", []).map_err(|e| e.to_string())?;
            c.execute("INSERT INTO shortlink_chains(task_id,hop,url_hash,host,provider,state,updated_at) VALUES('t1',0,'h0','short.test','generic','resolved',102.0)", []).map_err(|e| e.to_string())?;
            c.execute("INSERT INTO provider_attempts(task_id,source_fingerprint,provider_id,route_profile_id,outcome,status_code,started_at,ended_at) VALUES('t1','fp1','generic','direct','resolved',200,101.0,104.0)", []).map_err(|e| e.to_string())?;
            c.execute("INSERT INTO route_attempts(task_id,profile_id,outcome,reason,started_at,ended_at) VALUES('t1','direct','ok',NULL,101.0,102.0)", []).map_err(|e| e.to_string())?;
            c.execute("INSERT INTO plugin_health(plugin_id,version,enabled,quarantined,failure_count,last_error,updated_at) VALUES('gofile','1.0',1,1,3,'err',10.0)", []).map_err(|e| e.to_string())?;
            Ok(())
        }).unwrap();

        assert_eq!(try_handle(&store, "task_transitions", &json!({"id": "t1"})).unwrap().unwrap().as_array().unwrap().len(), 1);
        assert_eq!(try_handle(&store, "list_shortlink_chain", &json!({"task_id": "t1"})).unwrap().unwrap().as_array().unwrap().len(), 1);
        assert_eq!(try_handle(&store, "list_provider_attempts", &json!({"task_id": "t1", "source_fingerprint": "fp1"})).unwrap().unwrap().as_array().unwrap().len(), 1);
        assert_eq!(try_handle(&store, "list_route_attempts", &json!({"task_id": "t1"})).unwrap().unwrap().as_array().unwrap().len(), 1);
        assert_eq!(try_handle(&store, "list_plugin_health", &json!({})).unwrap().unwrap().as_array().unwrap().len(), 1);

        let ph = try_handle(&store, "set_plugin_state", &json!({"plugin_id": "gofile", "enabled": false, "quarantined": false})).unwrap().unwrap();
        assert_eq!(ph["enabled"], false);
        assert_eq!(ph["quarantined"], false);
        assert_eq!(ph["failure_count"], 0);
        assert!(try_handle(&store, "set_plugin_state", &json!({"plugin_id": "unseeded_plugin", "enabled": true})).unwrap().is_none());

        let mig = try_handle(&store, "migration_status", &json!({})).unwrap().unwrap();
        assert_eq!(mig["version"], 8);
        assert!(mig["tables"].as_array().unwrap().iter().any(|t| t == "tasks"));

        let custom_dl = dir.join("custom_dl");
        let set_dl = try_handle(&store, "set_download_directory", &json!({"directory": custom_dl.to_string_lossy()})).unwrap().unwrap();
        assert_eq!(set_dl["valid"], true);
        assert!(custom_dl.is_dir());
        assert!(set_dl["free_bytes"].as_u64().is_some_and(|b| b > 0));

        assert_eq!(try_handle(&store, "set_archive_directory", &json!({"directory": dir.join("arch").to_string_lossy()})).unwrap().unwrap()["valid"], true);
        assert_eq!(try_handle(&store, "get_archive_directory", &json!({})).unwrap().unwrap()["valid"], true);
        let _ = std::fs::remove_dir_all(&dir);
    }
}

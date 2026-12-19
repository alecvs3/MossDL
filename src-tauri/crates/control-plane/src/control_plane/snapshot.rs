//! Revision-aware `ui_snapshot` builder matching `EngineService._ui_snapshot`.

use crate::control_plane::store::RustTaskStore;
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use std::collections::HashSet;
use std::sync::OnceLock;

const PLUGINS_INDEX_JSON: &str = include_str!("../../../../../plugins/plugins_index.json");

pub const ALL_SNAPSHOT_SECTIONS: &[&str] = &[
    "tasks",
    "linkgrabber",
    "queues",
    "accounts",
    "routes",
    "providers",
    "captcha_pending",
    "bandwidth",
    "notifications",
    "capabilities",
    "transfer_canary",
    "health",
    "settings",
];

/// Build a `ui_snapshot` response directly from SQLite with revision-aware delta omission.
///
/// Matches `EngineService._ui_snapshot(sections, known_revisions)` in `engine/service.py`:
/// - `revision`: current `ui_settings_revision` integer
/// - `section_revisions`: map of revision tokens for delta-tracked sections
/// - `unchanged_sections`: list of sections omitted because `known_revisions[sec]` matched
/// - Populated section payloads for every requested section whose revision changed (or is untracked).
pub fn build_ui_snapshot(
    store: &RustTaskStore,
    params: &Value,
    cnl_status: Value,
    engine_ready: bool,
) -> Result<Value, String> {
    let requested: Vec<&str> = match params.get("sections").and_then(Value::as_array) {
        Some(arr) if !arr.is_empty() => arr
            .iter()
            .filter_map(Value::as_str)
            .filter(|s| ALL_SNAPSHOT_SECTIONS.contains(s))
            .collect(),
        _ => ALL_SNAPSHOT_SECTIONS.to_vec(),
    };

    let known: &Map<String, Value> = match params.get("known_revisions").and_then(Value::as_object) {
        Some(obj) => obj,
        None => &EMPTY_MAP,
    };

    let settings_rev = store
        .get_setting("ui_settings_revision")?
        .and_then(|v| v.as_i64())
        .unwrap_or(0);
    let db_ver = store.db_data_version()?;

    let mut result = Map::new();
    result.insert("revision".into(), json!(settings_rev));
    let mut section_revisions = Map::new();
    let mut unchanged: Vec<Value> = Vec::new();

    for sec in requested {
        match sec {
            "tasks" => {
                let rev = format!("{}:0:{}", store.tasks_revision(), db_ver);
                check_static_section(
                    "tasks",
                    Value::String(rev),
                    known,
                    &mut section_revisions,
                    &mut unchanged,
                    &mut result,
                    || Ok(Value::Array(store.list_tasks()?)),
                )?;
            }
            "linkgrabber" => {
                let rev = format!("{}:{}", store.links_revision(), db_ver);
                check_static_section(
                    "linkgrabber",
                    Value::String(rev),
                    known,
                    &mut section_revisions,
                    &mut unchanged,
                    &mut result,
                    || Ok(Value::Array(store.list_links()?)),
                )?;
            }
            "settings" => {
                let rev = format!("rs:{}:{}", settings_rev, db_ver);
                check_static_section(
                    "settings",
                    Value::String(rev),
                    known,
                    &mut section_revisions,
                    &mut unchanged,
                    &mut result,
                    || store.get_settings(),
                )?;
            }
            "captcha_pending" => {
                // Pending interactive challenges only exist while Python is actively running.
                let cap_rev = Value::String("empty".into());
                section_revisions.insert("captcha_pending".into(), cap_rev.clone());
                if known.get("captcha_pending") == Some(&cap_rev) {
                    unchanged.push(Value::String("captcha_pending".into()));
                } else {
                    result.insert("captcha_pending".into(), json!([]));
                }
            }
            "routes" => {
                let data = Value::Array(store.list_route_profiles()?);
                check_hashed_section(
                    "routes",
                    data,
                    known,
                    &mut section_revisions,
                    &mut unchanged,
                    &mut result,
                );
            }
            "providers" => {
                let disabled: HashSet<String> = store
                    .get_setting("disabled_plugins")?
                    .and_then(|v| v.as_array().cloned())
                    .unwrap_or_default()
                    .into_iter()
                    .filter_map(|v| v.as_str().map(String::from))
                    .collect();
                let data = Value::Array(embedded_provider_catalog(&disabled));
                check_hashed_section(
                    "providers",
                    data,
                    known,
                    &mut section_revisions,
                    &mut unchanged,
                    &mut result,
                );
            }
            "queues" => {
                result.insert("queues".into(), Value::Array(store.list_queues()?));
            }
            "accounts" => {
                result.insert("accounts".into(), Value::Array(store.list_accounts()?));
            }
            "bandwidth" => {
                result.insert("bandwidth".into(), Value::Array(store.list_bandwidth_profiles()?));
            }
            "notifications" => {
                result.insert(
                    "notifications".into(),
                    Value::Array(store.list_notification_sinks()?),
                );
            }
            "capabilities" => {
                result.insert("capabilities".into(), default_capabilities());
            }
            "transfer_canary" => {
                result.insert("transfer_canary".into(), default_canary_status());
            }
            "health" => {
                result.insert(
                    "health".into(),
                    json!({
                        "ok": true,
                        "engine_paused": false,
                        "engine_ready": engine_ready,
                        "active_tasks": 0,
                        "plugins": store.list_plugin_health()?,
                        "provider_health": store.list_provider_health_snapshots()?,
                        "cnl": cnl_status.clone(),
                    }),
                );
            }
            _ => {}
        }
    }

    if !section_revisions.is_empty() {
        result.insert("section_revisions".into(), Value::Object(section_revisions));
    }
    if !unchanged.is_empty() {
        result.insert("unchanged_sections".into(), Value::Array(unchanged));
    }
    Ok(Value::Object(result))
}

static EMPTY_MAP: std::sync::LazyLock<Map<String, Value>> = std::sync::LazyLock::new(Map::new);

fn check_static_section<F>(
    name: &str,
    rev: Value,
    known: &Map<String, Value>,
    section_revisions: &mut Map<String, Value>,
    unchanged: &mut Vec<Value>,
    result: &mut Map<String, Value>,
    builder: F,
) -> Result<(), String>
where
    F: FnOnce() -> Result<Value, String>,
{
    section_revisions.insert(name.to_string(), rev.clone());
    if known.get(name) == Some(&rev) {
        unchanged.push(Value::String(name.to_string()));
        return Ok(());
    }
    result.insert(name.to_string(), builder()?);
    Ok(())
}

fn check_hashed_section(
    name: &str,
    data: Value,
    known: &Map<String, Value>,
    section_revisions: &mut Map<String, Value>,
    unchanged: &mut Vec<Value>,
    result: &mut Map<String, Value>,
) {
    let digest = Value::String(short_digest(&data));
    section_revisions.insert(name.to_string(), digest.clone());
    if known.get(name) == Some(&digest) {
        unchanged.push(Value::String(name.to_string()));
        return;
    }
    result.insert(name.to_string(), data);
}

fn short_digest(val: &Value) -> String {
    let bytes = serde_json::to_vec(val).unwrap_or_default();
    let hash = Sha256::digest(&bytes);
    let mut hex = String::with_capacity(16);
    for b in &hash[..8] {
        use std::fmt::Write;
        let _ = write!(&mut hex, "{b:02x}");
    }
    hex
}

fn embedded_provider_catalog(disabled: &HashSet<String>) -> Vec<Value> {
    static PARSED_INDEX: OnceLock<Vec<Value>> = OnceLock::new();
    let base = PARSED_INDEX.get_or_init(|| {
        let parsed: Value = serde_json::from_str(PLUGINS_INDEX_JSON).unwrap_or_else(|_| json!({}));
        parsed
            .get("plugins")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default()
            .into_iter()
            .filter_map(|entry| {
                let manifest = entry.get("manifest")?;
                let id = manifest.get("id").and_then(Value::as_str)?;
                let display_name = manifest
                    .get("display_name")
                    .and_then(Value::as_str)
                    .unwrap_or(id);
                let category = manifest
                    .get("category")
                    .and_then(Value::as_str)
                    .unwrap_or("file-host");
                let hosts = manifest.get("hosts").cloned().unwrap_or_else(|| json!([]));
                let capabilities = manifest.get("capabilities").cloned().unwrap_or_else(|| json!({}));
                let roles = manifest.get("roles").cloned().unwrap_or_else(|| json!([]));
                let version = manifest.get("version").and_then(Value::as_str).unwrap_or("1.0.0");
                Some(json!({
                    "id": id,
                    "display_name": display_name,
                    "category": category,
                    "hosts": hosts,
                    "capabilities": capabilities,
                    "roles": roles,
                    "version": version,
                    "enabled": true,
                }))
            })
            .collect()
    });
    if disabled.is_empty() {
        return base.clone();
    }
    base.iter()
        .cloned()
        .map(|mut item| {
            if let Some(obj) = item.as_object_mut() {
                let id = obj.get("id").and_then(Value::as_str).unwrap_or("");
                if disabled.contains(id) {
                    obj.insert("enabled".into(), Value::Bool(false));
                }
            }
            item
        })
        .collect()
}

fn default_capabilities() -> Value {
    json!({
        "rust": {
            "available": true,
            "segmented": true,
            "ranges": true,
            "http2": true
        },
        "custom": {
            "available": true,
            "segmented": true,
            "ranges": true
        }
    })
}

fn default_canary_status() -> Value {
    json!({
        "enabled": false,
        "scope": "operation",
        "fallback_backend": "custom",
        "failure_classes": [],
        "disabled_until": Value::Null,
        "reason": Value::Null
    })
}

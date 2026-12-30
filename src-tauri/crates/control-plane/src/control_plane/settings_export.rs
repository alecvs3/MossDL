//! Canonical Settings Export / Import / Diff engine driven by `engine/settings_schema.json`.
//!
//! Mirrors `engine/settings_export.py` so exporting, previewing, and importing non-route
//! settings never needs to spawn Python.

use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::sync::OnceLock;

pub const EXPORT_FORMAT: &str = "mossdl-settings";
pub const EXPORT_VERSION: u64 = 1;

const SETTINGS_SCHEMA_JSON: &str = include_str!("../../../../../engine/settings_schema.json");

const SECRET_SUBSTRINGS: &[&str] = &[
    "password",
    "secret",
    "token",
    "apikey",
    "api_key",
    "cookie",
    "credential",
    "privatekey",
    "private_key",
];

const EXECUTABLE_SUBSTRINGS: &[&str] = &[
    "ffmpegpath",
    "customffmpeg",
    "mediaffmpeg",
    "sevenzip",
    "7zip",
    "browserpath",
    "execpath",
    "binarypath",
];

#[derive(Debug, Clone, PartialEq)]
pub struct SettingDiffEntry {
    pub section: String,
    pub key: String,
    pub current_value: Value,
    pub incoming_value: Value,
    pub default_checked: bool,
    pub warning: Option<&'static str>,
}

fn load_schema() -> &'static Map<String, Value> {
    static SCHEMA: OnceLock<Map<String, Value>> = OnceLock::new();
    SCHEMA.get_or_init(|| {
        serde_json::from_str::<Value>(SETTINGS_SCHEMA_JSON)
            .ok()
            .and_then(|v| v.get("sections").and_then(Value::as_object).cloned())
            .unwrap_or_default()
    })
}

fn is_secret_key(key: &str) -> bool {
    let low = key.to_ascii_lowercase();
    SECRET_SUBSTRINGS.iter().any(|tok| low.contains(tok))
}

fn is_executable_key(key: &str) -> bool {
    let low = key.to_ascii_lowercase();
    EXECUTABLE_SUBSTRINGS.iter().any(|tok| low.contains(tok))
}

fn sanitize_section(values: &Map<String, Value>) -> Map<String, Value> {
    let mut out = Map::new();
    for (k, v) in values {
        if is_secret_key(k) {
            continue;
        }
        let cleaned = match v {
            Value::Object(obj) => Value::Object(sanitize_section(obj)),
            Value::Array(arr) => Value::Array(
                arr.iter()
                    .map(|item| match item {
                        Value::Object(obj) => Value::Object(sanitize_section(obj)),
                        other => other.clone(),
                    })
                    .collect(),
            ),
            other => other.clone(),
        };
        out.insert(k.clone(), cleaned);
    }
    out
}

pub fn export_settings(settings: &Value) -> Value {
    let schema = load_schema();
    let mut payload = Map::new();
    if let Some(obj) = settings.as_object() {
        for (section, values) in obj {
            if !schema.contains_key(section) {
                continue;
            }
            if let Some(sec_obj) = values.as_object() {
                payload.insert(section.clone(), Value::Object(sanitize_section(sec_obj)));
            }
        }
    }
    json!({
        "format": EXPORT_FORMAT,
        "version": EXPORT_VERSION,
        "settings": payload,
    })
}

pub fn export_settings_text(settings: &Value) -> Result<String, String> {
    let bundle = export_settings(settings);
    serde_json::to_string_pretty(&bundle).map_err(|e| format!("failed to serialize settings export: {e}"))
}

pub fn parse_import_bundle(
    raw: &Value,
) -> Result<(BTreeMap<String, Map<String, Value>>, BTreeSet<String>), String> {
    let owned: Value;
    let data = if let Some(s) = raw.as_str() {
        owned = serde_json::from_str::<Value>(s)
            .map_err(|e| format!("invalid settings export JSON: {e}"))?;
        &owned
    } else {
        raw
    };

    let obj = data
        .as_object()
        .ok_or_else(|| "not a valid MossDL settings export".to_string())?;
    if obj.get("format").and_then(Value::as_str) != Some(EXPORT_FORMAT) {
        return Err("not a valid MossDL settings export".into());
    }
    let body = obj
        .get("settings")
        .and_then(Value::as_object)
        .ok_or_else(|| "settings export is missing the 'settings' object".to_string())?;

    let schema = load_schema();
    let mut accepted: BTreeMap<String, Map<String, Value>> = BTreeMap::new();
    let mut unknown_sections: BTreeSet<String> = BTreeSet::new();

    for (section, values) in body {
        let Some(sec_obj) = values.as_object() else {
            continue;
        };
        let cleaned = sanitize_section(sec_obj);
        let Some(sec_spec) = schema.get(section).and_then(Value::as_object) else {
            unknown_sections.insert(section.clone());
            continue;
        };
        let mut known_vals = Map::new();
        let mut has_unknown = false;
        for (k, v) in cleaned {
            // Who schedules is this app's own state and on no page; an old export would turn it back.
            if section == "general" && k == "orchestratorMode" {
                continue;
            }
            if sec_spec.contains_key(&k) {
                known_vals.insert(k, v);
            } else {
                has_unknown = true;
            }
        }
        if !known_vals.is_empty() {
            accepted.insert(section.clone(), known_vals);
        }
        if has_unknown {
            unknown_sections.insert(section.clone());
        }
    }

    Ok((accepted, unknown_sections))
}

pub fn compute_settings_diff(
    current: &Value,
    incoming: &BTreeMap<String, Map<String, Value>>,
) -> Vec<SettingDiffEntry> {
    let mut diffs = Vec::new();
    for (section, values) in incoming {
        let cur_sec = current
            .get(section)
            .and_then(Value::as_object);
        let mut sorted_keys: Vec<&String> = values.keys().collect();
        sorted_keys.sort();
        for key in sorted_keys {
            if is_secret_key(key) {
                continue;
            }
            let new_val = &values[key];
            let old_val = cur_sec
                .and_then(|m| m.get(key))
                .cloned()
                .unwrap_or(Value::Null);
            if old_val == *new_val {
                continue;
            }
            let is_exec = is_executable_key(key);
            diffs.push(SettingDiffEntry {
                section: section.clone(),
                key: key.clone(),
                current_value: old_val,
                incoming_value: new_val.clone(),
                default_checked: !is_exec,
                warning: if is_exec { Some("executable_path") } else { None },
            });
        }
    }
    diffs
}

pub fn diffs_to_json(diffs: &[SettingDiffEntry]) -> Value {
    Value::Array(
        diffs
            .iter()
            .map(|d| {
                json!({
                    "section": d.section,
                    "key": d.key,
                    "current_value": d.current_value,
                    "incoming_value": d.incoming_value,
                    "default_checked": d.default_checked,
                    "warning": d.warning,
                })
            })
            .collect(),
    )
}

pub fn build_selected_patch(
    diffs: &[SettingDiffEntry],
    raw_selected: Option<&Value>,
) -> (Value, usize) {
    let selected: BTreeSet<(String, String)> = if let Some(arr) = raw_selected.and_then(Value::as_array) {
        arr.iter()
            .filter_map(|item| {
                let obj = item.as_object()?;
                let sec = obj.get("section")?.as_str()?.to_string();
                let key = obj.get("key")?.as_str()?.to_string();
                Some((sec, key))
            })
            .collect()
    } else {
        diffs
            .iter()
            .filter(|d| d.default_checked)
            .map(|d| (d.section.clone(), d.key.clone()))
            .collect()
    };

    let mut patch = Map::new();
    for d in diffs {
        if !selected.contains(&(d.section.clone(), d.key.clone())) {
            continue;
        }
        let sec = patch
            .entry(d.section.clone())
            .or_insert_with(|| Value::Object(Map::new()));
        if let Some(sec_obj) = sec.as_object_mut() {
            sec_obj.insert(d.key.clone(), d.incoming_value.clone());
        }
    }
    (Value::Object(patch), selected.len())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn export_strips_secrets_and_unknown_sections() {
        let current = json!({
            "general": { "autoStart": true, "api_token": "shh" },
            "network": { "connectionsPerFile": 4, "proxyPassword": "nope" },
            "not_a_real_section": { "foo": 1 }
        });
        let bundle = export_settings(&current);
        assert_eq!(bundle["format"], EXPORT_FORMAT);
        assert_eq!(bundle["version"], EXPORT_VERSION);
        assert_eq!(bundle["settings"]["general"]["autoStart"], true);
        assert!(bundle["settings"]["general"].get("api_token").is_none());
        assert!(bundle["settings"]["network"].get("proxyPassword").is_none());
        assert!(bundle["settings"].get("not_a_real_section").is_none());
    }

    #[test]
    fn import_diff_flags_executable_paths_unchecked() {
        let current = json!({
            "network": { "connectionsPerFile": 4 },
            "archives": { "sevenZipPath": "" }
        });
        let bundle = json!({
            "format": EXPORT_FORMAT,
            "version": EXPORT_VERSION,
            "settings": {
                "network": { "connectionsPerFile": 8 },
                "archives": { "sevenZipPath": "C:\\evil\\7z.exe" },
                "futureSection": { "x": true }
            }
        });
        let (accepted, unknown) = parse_import_bundle(&bundle).unwrap();
        assert!(unknown.contains("futureSection"));
        let diffs = compute_settings_diff(&current, &accepted);
        let net = diffs.iter().find(|d| d.key == "connectionsPerFile").unwrap();
        assert!(net.default_checked);
        assert_eq!(net.warning, None);
        if let Some(sz) = diffs.iter().find(|d| d.key == "sevenZipPath") {
            assert!(!sz.default_checked);
            assert_eq!(sz.warning, Some("executable_path"));
        }
    }
}

//! Canonical UI settings schema & validated state backed by `engine/settings_schema.json`.
//!
//! Single Source of Truth shared across Python (`engine/settings_schema.py`),
//! Rust control-plane (`control-plane/src/control_plane/store.rs`),
//! TypeScript (`src/figma/settingsSchema.ts`), and `mossdl-ui-model`.

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::BTreeMap;
use std::sync::OnceLock;

const SETTINGS_SCHEMA_JSON: &str = include_str!("../../../../engine/settings_schema.json");

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum SettingType {
    Boolean,
    Number,
    String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SettingSpec {
    #[serde(rename = "type")]
    pub setting_type: SettingType,
    pub default: Value,
    #[serde(default)]
    pub min: Option<f64>,
    #[serde(default)]
    pub max: Option<f64>,
    #[serde(rename = "enum", default)]
    pub enum_values: Option<Vec<String>>,
    #[serde(default)]
    pub capability: Option<String>,
}

#[derive(Debug, Deserialize)]
struct RawSettingsSchema {
    sections: BTreeMap<String, BTreeMap<String, SettingSpec>>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SettingsSchema {
    pub sections: BTreeMap<String, BTreeMap<String, SettingSpec>>,
}

static GLOBAL_SCHEMA: OnceLock<SettingsSchema> = OnceLock::new();

fn humanize_camel_case(key: &str) -> String {
    let mut out = String::with_capacity(key.len() + 8);
    for (idx, ch) in key.chars().enumerate() {
        if ch.is_ascii_uppercase() && idx > 0 {
            out.push(' ');
        }
        out.push(ch.to_ascii_lowercase());
    }
    out
}

impl SettingsSchema {
    /// Returns a static reference to the parsed canonical `engine/settings_schema.json`.
    pub fn global() -> &'static Self {
        GLOBAL_SCHEMA.get_or_init(|| {
            let raw: RawSettingsSchema = serde_json::from_str(SETTINGS_SCHEMA_JSON)
                .expect("engine/settings_schema.json must be valid canonical settings JSON");
            Self { sections: raw.sections }
        })
    }

    /// Loads the parsed canonical `engine/settings_schema.json` sections and field specs.
    pub fn load() -> Self {
        Self::global().clone()
    }

    /// Look up one field specification by `(section, key)`.
    pub fn get(&self, section: &str, key: &str) -> Option<&SettingSpec> {
        self.sections.get(section).and_then(|sec| sec.get(key))
    }

    /// Total number of canonical setting keys across all sections.
    pub fn key_count(&self) -> usize {
        self.sections.values().map(BTreeMap::len).sum()
    }

    /// Strictly validate `value` against the canonical type, numeric range, and enum constraints.
    pub fn validate(&self, section: &str, key: &str, value: &Value) -> Result<(), String> {
        let sec = self
            .sections
            .get(section)
            .ok_or_else(|| format!("unknown UI settings section: {section}"))?;
        let spec = sec
            .get(key)
            .ok_or_else(|| format!("unknown UI setting: {section}.{key}"))?;

        match spec.setting_type {
            SettingType::Boolean => {
                if !value.is_boolean() {
                    return Err(format!("{section}.{key} must be boolean"));
                }
            }
            SettingType::Number => {
                let num = value
                    .as_f64()
                    .filter(|v| v.is_finite())
                    .ok_or_else(|| format!("{section}.{key} must be a finite number"))?;
                if let Some(min) = spec.min {
                    if num < min {
                        return Err(format!("{section}.{key} must be at least {min} (got {num})"));
                    }
                }
                if let Some(max) = spec.max {
                    if num > max {
                        return Err(format!("{section}.{key} must be at most {max} (got {num})"));
                    }
                }
            }
            SettingType::String => {
                let s = value
                    .as_str()
                    .ok_or_else(|| format!("{section}.{key} must be string"))?;
                if let Some(allowed) = &spec.enum_values {
                    if !allowed.iter().any(|item| item == s) {
                        return Err(format!(
                            "{section}.{key} must be one of [{}] (got '{s}')",
                            allowed.join(", ")
                        ));
                    }
                }
            }
        }
        Ok(())
    }

    /// Instant case-insensitive `Ctrl+F` search over canonical settings.
    /// Returns matching `(section, key)` pairs in deterministic sorted order.
    pub fn search(&self, query: &str) -> Vec<(String, String)> {
        let q = query.trim().to_lowercase();
        if q.is_empty() {
            return Vec::new();
        }
        let mut matches = Vec::new();
        for (section, fields) in &self.sections {
            let sec_lower = section.to_lowercase();
            for key in fields.keys() {
                let key_lower = key.to_lowercase();
                let dotted = format!("{sec_lower}.{key_lower}");
                let humanized = humanize_camel_case(key);
                if sec_lower.contains(&q)
                    || key_lower.contains(&q)
                    || dotted.contains(&q)
                    || humanized.contains(&q)
                {
                    matches.push((section.clone(), key.clone()));
                }
            }
        }
        matches
    }
}

/// Validated runtime settings map hydrated from `engine/settings_schema.json`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SettingsState {
    pub values: BTreeMap<String, BTreeMap<String, Value>>,
}

impl Default for SettingsState {
    fn default() -> Self {
        Self::defaults()
    }
}

impl SettingsState {
    /// Constructs a fresh settings map containing every canonical default from
    /// `engine/settings_schema.json`.
    pub fn defaults() -> Self {
        let schema = SettingsSchema::global();
        let mut values = BTreeMap::new();
        for (section, fields) in &schema.sections {
            let mut sec_map = BTreeMap::new();
            for (key, spec) in fields {
                sec_map.insert(key.clone(), spec.default.clone());
            }
            values.insert(section.clone(), sec_map);
        }
        Self { values }
    }

    /// Read a setting value by `(section, key)`.
    pub fn get(&self, section: &str, key: &str) -> Option<&Value> {
        self.values.get(section).and_then(|sec| sec.get(key))
    }

    pub fn get_str(&self, section: &str, key: &str) -> Option<&str> {
        self.get(section, key).and_then(Value::as_str)
    }

    pub fn get_bool(&self, section: &str, key: &str) -> Option<bool> {
        self.get(section, key).and_then(Value::as_bool)
    }

    pub fn get_f64(&self, section: &str, key: &str) -> Option<f64> {
        self.get(section, key).and_then(Value::as_f64)
    }

    /// Validate and mutate one setting. Returns `Ok(true)` if the stored value
    /// changed, `Ok(false)` if it was already equal, or `Err(reason)` if rejected.
    pub fn set(&mut self, section: &str, key: &str, value: Value) -> Result<bool, String> {
        SettingsSchema::global().validate(section, key, &value)?;
        let sec = self.values.entry(section.to_string()).or_default();
        if sec.get(key) == Some(&value) {
            return Ok(false);
        }
        sec.insert(key.to_string(), value);
        Ok(true)
    }
}

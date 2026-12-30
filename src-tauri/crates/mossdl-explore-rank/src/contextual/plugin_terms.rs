//! Embedded plugin free-download metadata (`plugins/plugins_index.json`).
//! Exact zero-I/O port of `engine/explore_mirror_choice.py`.

use std::collections::{HashMap, HashSet};
use std::sync::OnceLock;

use serde_json::{json, Value};

use crate::dom_tools::is_storage_host;

const PLUGINS_INDEX_JSON: &str = include_str!("../../../../../plugins/plugins_index.json");
const FREE_QUOTAS: &[&str] = &["none", "slows", "unknown", "limited"];
const QUALITY: &[f64] = &[1.6, 1.2, 0.0, -1.0];
const LONG_CALL_SECS: f64 = 120.0;

#[derive(Debug, Clone)]
pub struct PluginTermsEntry {
    pub plugin_id: String,
    pub quota: Option<String>,
    pub asks: Option<Value>,
    pub call_seconds: f64,
}

fn plugin_map() -> &'static HashMap<String, PluginTermsEntry> {
    static MAP: OnceLock<HashMap<String, PluginTermsEntry>> = OnceLock::new();
    MAP.get_or_init(|| {
        let mut out = HashMap::new();
        let Ok(root) = serde_json::from_str::<Value>(PLUGINS_INDEX_JSON) else {
            return out;
        };
        let Some(entries) = root.get("plugins").and_then(Value::as_array) else {
            return out;
        };
        for entry in entries {
            let pid = entry.get("id").and_then(Value::as_str).unwrap_or("").to_string();
            let manifest = entry.get("manifest").unwrap_or(entry);
            let free = manifest.get("free_download");
            let quota = free.and_then(|f| f.get("quota")).and_then(Value::as_str).map(str::to_string);
            let asks = free.and_then(|f| f.get("asks")).cloned();
            let call_seconds = manifest
                .pointer("/limits/call_seconds")
                .and_then(Value::as_f64)
                .unwrap_or(0.0);
            let hosts = manifest
                .get("hosts")
                .or_else(|| manifest.pointer("/match/hosts"))
                .and_then(Value::as_array);
            if let Some(hosts) = hosts {
                for h in hosts {
                    if let Some(hs) = h.as_str() {
                        out.insert(
                            hs.to_ascii_lowercase(),
                            PluginTermsEntry {
                                plugin_id: pid.clone(),
                                quota: quota.clone(),
                                asks: asks.clone(),
                                call_seconds,
                            },
                        );
                    }
                }
            }
        }
        out
    })
}

pub fn plugin_for_host(host: &str) -> Option<&'static PluginTermsEntry> {
    let low = host.to_ascii_lowercase();
    let parts: Vec<&str> = low.split('.').collect();
    if parts.len() < 2 {
        return None;
    }
    let map = plugin_map();
    for at in 0..(parts.len() - 1) {
        let candidate = parts[at..].join(".");
        if let Some(found) = map.get(&candidate) {
            return Some(found);
        }
    }
    None
}

pub fn all_plugin_hosts() -> Vec<&'static str> {
    plugin_map().keys().map(String::as_str).collect()
}

pub fn on_host(host: &str, hosts: &[&str]) -> bool {
    let h = host.to_ascii_lowercase();
    hosts
        .iter()
        .any(|known| h == *known || h.ends_with(&format!(".{known}")))
}

pub fn recognised(host: &str) -> bool {
    is_storage_host(host) || plugin_for_host(host).is_some()
}

pub fn host_terms(host: &str) -> Option<Value> {
    let entry = plugin_for_host(host)?;
    let quota = entry.quota.as_deref()?;
    Some(json!({
        "quota": quota,
        "asks": entry.asks,
    }))
}

fn asks_rank(asks: &Option<Value>) -> u8 {
    match asks {
        None | Some(Value::Null) => 1,
        Some(Value::Bool(b)) => if *b { 2 } else { 0 },
        Some(Value::Array(a)) => if a.is_empty() { 0 } else { 2 },
        Some(Value::String(s)) => if s.is_empty() { 0 } else { 2 },
        Some(_) => 2,
    }
}

pub fn host_trouble(host: &str, cooling_hosts: &HashSet<String>) -> (bool, usize, u8, bool) {
    let norm = host.to_ascii_lowercase();
    let bare = norm.strip_prefix("www.").unwrap_or(&norm);
    let cooling = cooling_hosts.contains(bare) || cooling_hosts.contains(&format!("www.{bare}"));
    let entry = plugin_for_host(bare);
    let quota = entry
        .and_then(|e| e.quota.as_deref())
        .unwrap_or("unknown");
    let quota_idx = FREE_QUOTAS.iter().position(|&q| q == quota).unwrap_or(2);
    let asks = asks_rank(&entry.and_then(|e| e.asks.clone()));
    let slow = entry.map(|e| e.call_seconds > LONG_CALL_SECS).unwrap_or(false);
    (cooling, quota_idx, asks, slow)
}

pub fn effort(host: &str, cooling_hosts: &HashSet<String>) -> (bool, bool, bool, usize, u8, bool) {
    let (cooling, quota_idx, asks, slow) = host_trouble(host, cooling_hosts);
    (
        !recognised(host),
        cooling,
        plugin_for_host(host).is_none(),
        quota_idx,
        asks,
        slow,
    )
}

pub fn host_quality(hosts: &[String], cooling_hosts: &HashSet<String>) -> HashMap<String, f64> {
    let mut out = HashMap::new();
    let mut plugin_ids: HashSet<&str> = HashSet::new();
    let unique: HashSet<String> = hosts
        .iter()
        .filter(|h| !h.is_empty())
        .map(|h| h.to_ascii_lowercase().trim_start_matches("www.").to_string())
        .collect();
    for host in unique {
        if host_terms(&host).is_some() {
            if let Some(entry) = plugin_for_host(&host) {
                plugin_ids.insert(&entry.plugin_id);
            }
            let (cooling, quota_idx, asks, slow) = host_trouble(&host, cooling_hosts);
            let score = if cooling {
                -2.0
            } else {
                QUALITY[quota_idx]
                    + 0.2 * (1.0 - f64::from(asks))
                    - 0.1 * if slow { 1.0 } else { 0.0 }
            };
            out.insert(host, score);
        }
    }
    if plugin_ids.len() > 1 {
        out
    } else {
        HashMap::new()
    }
}

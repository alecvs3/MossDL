//! Narrow host-dependency trait boundary between `mossdl-explore` and `mossdl-control-plane`.
//! Prevents circular crate dependencies and keeps Explore 100% testable with mock/loopback hosts.

use std::collections::BTreeMap;
use std::path::PathBuf;

use serde::{Deserialize, Serialize};
use serde_json::Value;

pub const FALLBACK_PREFIX: &str = "[EXPLORE_FALLBACK_PYTHON]";

/// Route resolution decision returned by `control-plane::direct_route`.
/// Explore NEVER falls back to a direct socket when a route requires Python or is held/blocked.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub enum ExploreRoute {
    Direct,
    Proxy {
        profile_id: String,
        proxy_url: String,
    },
    /// WireGuard, proxies with credentials, Tailscale, macOS VPNs, etc. -> escalate to Python!
    FallbackToPython {
        reason: String,
    },
    /// VPN off with `allowDirectFallback=false`, or invalid endpoint -> refuse, never go direct!
    Blocked {
        reason: String,
    },
}

impl ExploreRoute {
    pub fn proxy_url(&self) -> Option<&str> {
        match self {
            Self::Proxy { proxy_url, .. } => Some(proxy_url.as_str()),
            _ => None,
        }
    }

    pub fn profile_id(&self) -> &str {
        match self {
            Self::Direct => "direct",
            Self::Proxy { profile_id, .. } => profile_id.as_str(),
            Self::FallbackToPython { .. } => "python",
            Self::Blocked { .. } => "blocked",
        }
    }
}

/// Result of a native Wave 7 RPC call: either handled natively or explicitly escalated to Python.
#[derive(Debug, Clone)]
pub enum ExploreOutcome {
    Handled(Value),
    FallbackToPython { reason: String },
}

impl ExploreOutcome {
    pub fn fallback(reason: impl Into<String>) -> Self {
        Self::FallbackToPython {
            reason: format!("{FALLBACK_PREFIX} {}", reason.into()),
        }
    }
}

/// Snapshot of a task's refusal-relevant fields for `hosts_refusing`.
#[derive(Debug, Clone, Default)]
pub struct TaskRefusalSnapshot {
    pub source_url: String,
    pub state: String,
    pub user_action: Option<String>,
    pub failure_code: Option<String>,
    pub solver_active: bool,
    pub stage_entered_at: f64,
}

/// Saved domain credentials resolved from `SecretStore` (never logged).
#[derive(Debug, Clone, Default)]
pub struct SavedDomainAuth {
    pub username: String,
    pub password: String,
    pub cookies: String,
}

/// Trait implemented by `mossdl-control-plane` (and by test fakes in unit/loopback suites).
pub trait ExploreHostDeps: Send + Sync {
    fn data_dir(&self) -> PathBuf;
    fn plugins_dir(&self) -> Option<PathBuf>;

    /// Resolve active route via `direct_route.rs` / `vpn_watch.rs`.
    fn resolve_route(&self) -> ExploreRoute;

    /// Check whether a host is currently cooling down (remaining seconds > 0).
    fn host_cooldown_remaining_secs(&self, host: &str) -> f64;

    /// List tasks for `hosts_refusing` inspection.
    fn list_tasks_for_refusal(&self) -> Vec<TaskRefusalSnapshot>;

    /// Read current UI settings JSON (`general`, `network`, `captcha`, `routes`).
    fn ui_settings(&self) -> Value;

    /// Resolve saved Explore domain credentials from `SecretStore` (returns None if none saved).
    fn load_domain_auth(&self, domain_key: &str) -> Option<SavedDomainAuth>;

    /// Save Explore domain credentials into `SecretStore`.
    fn save_domain_auth(&self, domain_key: &str, auth: &SavedDomainAuth) -> Result<(), String>;

    /// Check whether a URL matches a dedicated provider plugin (`Some(plugin_id)`).
    fn match_dedicated_plugin(&self, url: &str) -> Option<String>;

    /// Check whether a plugin is natively implemented in `mossdl-plugins` (`recipe.jsonc`/`plugin.js`/mega).
    fn has_native_plugin(&self, plugin_id: &str) -> bool;

    /// Execute a crash-isolated RPC on the supervised `transfer-core` helper process
    /// (e.g. `explore_rank_page`, `probe_links`).
    fn call_helper_rpc(&self, method: &str, params: Value, timeout_ms: u64) -> Result<Value, String>;

    /// Emit a live UI event (`ExploreFileDetails`, `ExploreSolverProgress`, etc.).
    fn emit_event(&self, kind: &str, task_id: Option<&str>, payload: Value);

    /// Append a structured telemetry log entry to `shell.jsonl` (`DevLogSink`).
    fn log(&self, level: &str, subsystem: &str, message: &str, context: Option<Value>);

    /// Record a shortlink hop chain in SQLite (`shortlink_history`).
    fn record_shortlink_chain(&self, task_id: Option<&str>, input_url: &str, final_url: &str, hops: &Value);

    /// Read recent shortlink history from SQLite (`shortlink_history`).
    fn list_shortlink_history(&self, limit: usize) -> Value;

    /// Optional headers/extras helper for plugin checks.
    fn default_headers(&self) -> BTreeMap<String, String> {
        BTreeMap::new()
    }
}

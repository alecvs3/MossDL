//! MossDL Rust plugin runtime: declarative `recipe.jsonc` + sandboxed `rquickjs` VM.
//!
//! Design invariants:
//! - Zero silent cascade bails: every decline/fallback carries a structured reason string.
//! - Route-first networking: `ResolveContext.proxy_url` is passed to every live HTTP call.
//! - Deterministic offline testing: `PluginHttpClient` is implemented by both `LiveHttpClient`
//!   and `VcrHttpClient` (replaying `tests/canary/vcr/cassettes/*.vcr.json`).

pub mod browser_bridge;
pub mod http;
pub mod js;
pub mod native_mega;
pub mod recipe;
pub mod vcr;

use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::sync::Arc;

pub const FALLBACK_PREFIX: &str = "[RUST_PLUGIN_FALLBACK_PYTHON]";

/// Resolved downloadable item (wire-compatible with Python `ResolvedItem.to_dict()`).
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct PluginItem {
    pub provider: String,
    pub source_url: String,
    pub direct_url: Option<String>,
    pub filename: String,
    pub size: Option<u64>,
    #[serde(default)]
    pub headers: BTreeMap<String, String>,
    #[serde(default = "default_true")]
    pub accept_ranges: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub item_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub relative_path: Option<String>,
    #[serde(default)]
    pub metadata: BTreeMap<String, serde_json::Value>,
}

fn default_true() -> bool {
    true
}

/// Structured outcome from executing a Rust plugin (`recipe.jsonc` or `plugin.js`).
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(tag = "outcome", rename_all = "snake_case")]
pub enum PluginOutcome {
    Items {
        items: Vec<PluginItem>,
    },
    NeedsCaptcha {
        provider: String,
        kind: String,
        page_url: String,
        site_key: Option<String>,
        reason: String,
    },
    NeedsUser {
        provider: String,
        kind: String,
        message: String,
        details: BTreeMap<String, serde_json::Value>,
    },
    NotFound {
        provider: String,
        message: String,
    },
    RateLimited {
        provider: String,
        retry_after_secs: Option<u64>,
        message: String,
    },
    ProviderMappedError {
        provider: String,
        category: String,
        status: Option<u16>,
        message: String,
    },
    Metadata {
        provider: String,
        title: String,
        url: String,
        extra: BTreeMap<String, serde_json::Value>,
    },
    FallbackToPython {
        provider: String,
        reason: String,
    },
}

/// The host's side of a browser step: whether the route still holds, and who hears about progress.
#[derive(Clone, Default)]
pub struct BrowserHooks {
    pub gate: Option<mossdl_stealth_cdp::request::RouteGate>,
    pub stage: Option<mossdl_stealth_cdp::request::StageSink>,
    pub cancel: mossdl_stealth_cdp::request::CancelToken,
    /// The longest a browser step may take here.
    pub limit: Option<std::time::Duration>,
    /// Plugins are told that there is no browser: the caller could not use what it finds.
    pub off: bool,
}

impl std::fmt::Debug for BrowserHooks {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "BrowserHooks {{ gate: {}, stage: {} }}", self.gate.is_some(), self.stage.is_some())
    }
}

/// Per-invocation execution context passed to recipes and JS plugins.
#[derive(Debug, Clone, Default)]
pub struct ResolveContext {
    pub task_id: Option<String>,
    pub proxy_url: Option<String>,
    pub route_key: String,
    pub user_agent: String,
    pub operation: String,
    pub cookies: BTreeMap<String, String>,
    pub allowed_hosts: Vec<String>,
    pub browser: BrowserHooks,
}

impl ResolveContext {
    pub fn new(operation: impl Into<String>) -> Self {
        Self {
            task_id: None,
            proxy_url: None,
            route_key: "direct".to_string(),
            user_agent: http::DEFAULT_USER_AGENT.to_string(),
            operation: operation.into(),
            cookies: BTreeMap::new(),
            allowed_hosts: Vec::new(),
            browser: BrowserHooks::default(),
        }
    }
}

/// Unified Rust plugin engine dispatching to `recipe.jsonc` or `plugin.js` inside `plugins/<id>/`.
pub struct PluginEngine {
    plugins_root: PathBuf,
    http: Arc<dyn http::PluginHttpClient>,
}

impl PluginEngine {
    pub fn new(plugins_root: impl Into<PathBuf>, http: Arc<dyn http::PluginHttpClient>) -> Self {
        Self {
            plugins_root: plugins_root.into(),
            http,
        }
    }

    pub fn plugins_root(&self) -> &Path {
        &self.plugins_root
    }

    /// Returns true if `<plugins_root>/<plugin_id>` has a native Rust `recipe.jsonc`,
    /// `plugin.js`, or compiled native provider (`mega`, `transfer.it`).
    pub fn has_native_plugin(&self, plugin_id: &str) -> bool {
        if matches!(plugin_id, "mega" | "transfer.it" | "transferit") {
            return true;
        }
        let dir = self.plugins_root.join(plugin_id);
        dir.join("recipe.jsonc").is_file() || dir.join("plugin.js").is_file()
    }

    /// Execute a plugin by ID. Prefers compiled native providers (`mega`/`transfer.it`),
    /// then `recipe.jsonc`, then `plugin.js`, otherwise returns an explicit `FallbackToPython`.
    pub fn execute(
        &self,
        plugin_id: &str,
        url: &str,
        mut ctx: ResolveContext,
    ) -> PluginOutcome {
        if plugin_id == "mega" {
            return native_mega::resolve_mega(url, &ctx, self.http.as_ref());
        }
        if matches!(plugin_id, "transfer.it" | "transferit") {
            return native_mega::resolve_transferit(url, &ctx, self.http.as_ref());
        }
        let dir = self.plugins_root.join(plugin_id);
        let recipe_path = dir.join("recipe.jsonc");
        if recipe_path.is_file() {
            return match recipe::load_recipe_file(&recipe_path) {
                Ok(spec) => {
                    if ctx.allowed_hosts.is_empty() {
                        ctx.allowed_hosts = spec.allowed_hosts.clone();
                    }
                    recipe::run_recipe(&spec, url, &ctx, self.http.as_ref())
                }
                Err(err) => PluginOutcome::FallbackToPython {
                    provider: plugin_id.to_string(),
                    reason: format!("{FALLBACK_PREFIX} provider={plugin_id} recipe_load_error={err}"),
                },
            };
        }

        let js_path = dir.join("plugin.js");
        if js_path.is_file() {
            if ctx.allowed_hosts.is_empty() {
                ctx.allowed_hosts = load_manifest_hosts(&dir);
            }
            return js::run_js_file(plugin_id, &js_path, url, &ctx, self.http.clone());
        }

        PluginOutcome::FallbackToPython {
            provider: plugin_id.to_string(),
            reason: format!("{FALLBACK_PREFIX} provider={plugin_id} not_migrated_yet"),
        }
    }
}

/// Extract host allowlist from `manifest.jsonc` if present.
pub fn load_manifest_hosts(plugin_dir: &Path) -> Vec<String> {
    let manifest_path = plugin_dir.join("manifest.jsonc");
    let Ok(raw) = std::fs::read_to_string(&manifest_path) else {
        return Vec::new();
    };
    let Ok(val) = recipe::parse_jsonc(&raw) else {
        return Vec::new();
    };
    let mut hosts = Vec::new();
    if let Some(arr) = val.pointer("/match/hosts").and_then(|v| v.as_array()) {
        for item in arr {
            if let Some(s) = item.as_str() {
                hosts.push(s.to_ascii_lowercase());
            }
        }
    }
    if let Some(arr) = val.pointer("/permissions/network_hosts").and_then(|v| v.as_array()) {
        for item in arr {
            if let Some(s) = item.as_str() {
                hosts.push(s.to_ascii_lowercase());
            }
        }
    }
    hosts
}

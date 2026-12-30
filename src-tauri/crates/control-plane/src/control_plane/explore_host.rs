//! Control-plane host integration for Wave 7 `mossdl-explore`.
//!
//! Wires all 11 Explore RPC groups behind their hidden `general.exploreBackend*` settings
//! (with `MOSSDL_EXPLORE_*` env overrides for CI/testing), reuses `direct_route` (never
//! going direct on `Fallback` / `Blocked` / `Held`), `link_text::extract`, `CoreSession`
//! (`transfer-core`), `PluginIndexMatcher`, `ControlPlaneEventHub`, and `DevLogSink`.

use std::path::PathBuf;
use std::sync::{Arc, OnceLock};

use mossdl_explore::crawl::{self, CrawlOptions};
use mossdl_explore::extractors;
use mossdl_explore::follower::{self, FollowOptions};
use mossdl_explore::host_deps::{
    ExploreHostDeps, ExploreOutcome, ExploreRoute, SavedDomainAuth, TaskRefusalSnapshot,
};
use mossdl_explore::search;
use mossdl_explore::shortlink::{self, ShortlinkParams};
use mossdl_explore::simple;
use mossdl_explore::ExploreRuntime;
use serde_json::{json, Map, Value};
use sha2::{Digest, Sha256};
use url::Url;

use super::dev_log::DevLogSink;
use super::direct_transfer::{resolve_route_unthrottled, RouteCheck, RustDirectTransferHost, VpnProbe};
use super::events::ControlPlaneEventHub;
use super::keychain::Keychain;
use super::plugin_matcher::{PluginIndexMatcher, UrlMatchOutcome};
use super::router::{RouteDecision, RustControlPlane};
use super::store::RustTaskStore;
use super::wave4_rpc::now_secs;

fn explore_tokio_rt() -> &'static tokio::runtime::Runtime {
    static RT: OnceLock<tokio::runtime::Runtime> = OnceLock::new();
    RT.get_or_init(|| {
        tokio::runtime::Builder::new_multi_thread()
            .worker_threads(2)
            .thread_name("mossdl-explore")
            .enable_all()
            .build()
            .expect("explore tokio runtime")
    })
}

fn plugin_matcher() -> Option<&'static PluginIndexMatcher> {
    static MATCHER: OnceLock<Result<PluginIndexMatcher, String>> = OnceLock::new();
    MATCHER
        .get_or_init(|| {
            PluginIndexMatcher::from_json_str(include_str!(
                "../../../../../plugins/plugins_index.json"
            ))
        })
        .as_ref()
        .ok()
}

struct ControlPlaneExploreDeps {
    data_dir: PathBuf,
    store: Arc<RustTaskStore>,
    events: Arc<ControlPlaneEventHub>,
    dev_log: Arc<DevLogSink>,
    secrets: Arc<Keychain>,
    vpn: VpnProbe,
    core_rpc: Arc<dyn Fn(&str, Value, u64) -> Result<Value, String> + Send + Sync>,
}

impl ExploreHostDeps for ControlPlaneExploreDeps {
    fn data_dir(&self) -> PathBuf {
        self.data_dir.clone()
    }

    fn plugins_dir(&self) -> Option<PathBuf> {
        None
    }

    fn resolve_route(&self) -> ExploreRoute {
        let settings = self.store.get_settings().unwrap_or(Value::Null);
        match resolve_route_unthrottled(&self.store, &settings, None, &self.vpn) {
            Ok(RouteCheck::Ready(r)) => match r.proxy_url {
                Some(proxy_url) => ExploreRoute::Proxy {
                    profile_id: r.profile_id,
                    proxy_url,
                },
                None => ExploreRoute::Direct,
            },
            Ok(RouteCheck::Fallback(reason)) => ExploreRoute::FallbackToPython {
                reason: reason.to_string(),
            },
            Ok(RouteCheck::Blocked(reason)) => ExploreRoute::Blocked { reason },
            Ok(RouteCheck::Held { reason, detail }) => ExploreRoute::Blocked {
                reason: if detail.is_empty() { reason } else { format!("{reason}: {detail}") },
            },
            Err(err) => ExploreRoute::FallbackToPython { reason: err },
        }
    }

    fn host_cooldown_remaining_secs(&self, host: &str) -> f64 {
        let now = now_secs();
        self.store
            .get_host_concurrency_profile(host)
            .ok()
            .flatten()
            .map(|p| (p.cooldown_until - now).max(0.0))
            .unwrap_or(0.0)
    }

    fn list_tasks_for_refusal(&self) -> Vec<TaskRefusalSnapshot> {
        let Ok(tasks) = self.store.list_tasks() else {
            return Vec::new();
        };
        tasks
            .into_iter()
            .map(|t| {
                let failure_code = t
                    .pointer("/stage_detail/failure_code")
                    .or_else(|| t.get("failure_code"))
                    .and_then(Value::as_str)
                    .map(str::to_string);
                let solver_active = t
                    .pointer("/user_challenge/solver_active")
                    .and_then(Value::as_bool)
                    .unwrap_or(false)
                    || t.pointer("/user_challenge/verifying")
                        .and_then(Value::as_bool)
                        .unwrap_or(false)
                    || t.pointer("/stage_detail/solver_step")
                        .and_then(Value::as_str)
                        .is_some_and(|s| !s.is_empty());
                TaskRefusalSnapshot {
                    source_url: t.get("source_url").and_then(Value::as_str).unwrap_or("").to_string(),
                    state: t.get("state").and_then(Value::as_str).unwrap_or("").to_string(),
                    user_action: t.get("user_action").and_then(Value::as_str).map(str::to_string),
                    failure_code,
                    solver_active,
                    stage_entered_at: t.get("stage_entered_at").and_then(Value::as_f64).unwrap_or(0.0),
                }
            })
            .collect()
    }

    fn ui_settings(&self) -> Value {
        self.store.get_settings().unwrap_or_else(|_| json!({}))
    }

    fn load_domain_auth(&self, domain_key: &str) -> Option<SavedDomainAuth> {
        if !self.secrets.available() || domain_key.trim().is_empty() {
            return None;
        }
        let key = format!("explore:{}", domain_key.trim().to_ascii_lowercase());
        let map = self.secrets.provider_secrets(&key).ok()?;
        if map.is_empty() {
            return None;
        }
        Some(SavedDomainAuth {
            username: map.get("username").and_then(Value::as_str).unwrap_or("").to_string(),
            password: map.get("password").and_then(Value::as_str).unwrap_or("").to_string(),
            cookies: map.get("cookies").and_then(Value::as_str).unwrap_or("").to_string(),
        })
    }

    fn save_domain_auth(&self, domain_key: &str, auth: &SavedDomainAuth) -> Result<(), String> {
        if !self.secrets.available() || domain_key.trim().is_empty() {
            return Ok(());
        }
        let mut payload = Map::new();
        if !auth.username.is_empty() {
            payload.insert("username".to_string(), json!(auth.username));
        }
        if !auth.password.is_empty() {
            payload.insert("password".to_string(), json!(auth.password));
        }
        if !auth.cookies.is_empty() {
            payload.insert("cookies".to_string(), json!(auth.cookies));
        }
        if payload.is_empty() {
            return Ok(());
        }
        let key = format!("explore:{}", domain_key.trim().to_ascii_lowercase());
        self.secrets.set_provider_secrets(&key, &payload)?;
        Ok(())
    }

    fn match_dedicated_plugin(&self, url: &str) -> Option<String> {
        let matcher = plugin_matcher()?;
        match matcher.match_url(url) {
            UrlMatchOutcome::MatchedPlugin { plugin_id, .. } => Some(plugin_id),
            _ => None,
        }
    }

    fn has_native_plugin(&self, _plugin_id: &str) -> bool {
        // Wave 7 keeps plugin enumerate/describe on Python until recipes gain those ops.
        false
    }

    fn call_helper_rpc(&self, method: &str, params: Value, timeout_ms: u64) -> Result<Value, String> {
        (self.core_rpc)(method, params, timeout_ms)
    }

    fn emit_event(&self, kind: &str, task_id: Option<&str>, payload: Value) {
        let envelope = json!({
            "kind": kind,
            "task_id": task_id,
            "payload": payload,
        });
        self.events.emit_raw(kind, envelope);
    }

    fn log(&self, level: &str, subsystem: &str, message: &str, context: Option<Value>) {
        self.dev_log
            .record(level, "control_plane", subsystem, message, None, None, None, context, None);
    }

    fn record_shortlink_chain(&self, task_id: Option<&str>, _input: &str, _final_url: &str, hops: &Value) {
        let Some(tid) = task_id.filter(|s| !s.trim().is_empty()) else {
            return;
        };
        let Some(arr) = hops.as_array() else {
            return;
        };
        let now = now_secs();
        for (idx, hop) in arr.iter().enumerate() {
            let to_url = hop
                .get("to_url")
                .or_else(|| hop.get("from_url"))
                .and_then(Value::as_str)
                .unwrap_or("");
            let url_hash: String = Sha256::digest(to_url.as_bytes())
                .iter()
                .map(|b| format!("{b:02x}"))
                .collect();
            let host = Url::parse(to_url)
                .ok()
                .and_then(|u| u.host_str().map(str::to_string))
                .unwrap_or_default();
            let strategy = hop.get("strategy").and_then(Value::as_str).unwrap_or("shortlink");
            let err_opt: Option<String> = hop
                .get("error")
                .and_then(Value::as_str)
                .map(|e| e.chars().take(500).collect());
            let state = if err_opt.is_some() { "failed" } else { "resolved" };
            let hop_num = idx as i64;
            if let Err(err) = self.store.change(
                "INSERT INTO shortlink_chains(task_id,hop,url_hash,host,provider,state,error,updated_at) \
                 VALUES (?1,?2,?3,?4,?5,?6,?7,?8) \
                 ON CONFLICT(task_id,hop) DO UPDATE SET \
                 url_hash=excluded.url_hash,host=excluded.host,provider=excluded.provider,\
                 state=excluded.state,error=excluded.error,updated_at=excluded.updated_at",
                &[&tid, &hop_num, &url_hash, &host, &strategy, &state, &err_opt, &now],
            ) {
                self.dev_log.record(
                    "WARN",
                    "control_plane",
                    "explore:shortlink_history",
                    &format!("Failed to record shortlink hop: {err}"),
                    None,
                    Some(tid.to_string()),
                    None,
                    Some(json!({ "hop": hop_num, "host": host })),
                    None,
                );
            }
        }
    }

    fn list_shortlink_history(&self, limit: usize) -> Value {
        let lim = limit.clamp(1, 200) as i64;
        let rows = self
            .store
            .with_conn(|conn| {
                let mut stmt = conn
                    .prepare(
                        "SELECT task_id, hop, url_hash, host, provider, state, error, updated_at \
                         FROM shortlink_chains ORDER BY updated_at DESC, hop ASC LIMIT ?1",
                    )
                    .map_err(|e| e.to_string())?;
                let iter = stmt
                    .query_map([lim], |row| {
                        Ok(json!({
                            "task_id": row.get::<_, String>(0)?,
                            "hop": row.get::<_, i64>(1)?,
                            "url_hash": row.get::<_, String>(2)?,
                            "host": row.get::<_, String>(3)?,
                            "provider": row.get::<_, Option<String>>(4)?,
                            "state": row.get::<_, String>(5)?,
                            "error": row.get::<_, Option<String>>(6)?,
                            "updated_at": row.get::<_, f64>(7)?,
                        }))
                    })
                    .map_err(|e| e.to_string())?;
                let mut out = Vec::new();
                for item in iter {
                    out.push(item.map_err(|e| e.to_string())?);
                }
                Ok(out)
            })
            .unwrap_or_default();
        Value::Array(rows)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum ExploreGroup {
    Simple,
    Browse,
    PageWindow,
    PluginDetails,
}

fn classify_explore_method(method: &str) -> Option<ExploreGroup> {
    match method {
        "urls_extract" | "import_links_from_text" | "hosts_refusing" | "favicons_get" | "probe_links" => {
            Some(ExploreGroup::Simple)
        }
        "crawl_page_matrix"
        | "explore_search_cancel"
        | "shortlink_resolve"
        | "shortlink_resolve_recursive"
        | "shortlink_catalog"
        | "shortlink_list_supported_hosts"
        | "shortlink_bypass_vip_config"
        | "list_shortlink_chain"
        | "follow_download" => Some(ExploreGroup::Browse),
        "page_window_open" | "page_window_look" | "page_window_do" => Some(ExploreGroup::PageWindow),
        "enumerate" | "grabber_expand_url" | "explore_file_details" => Some(ExploreGroup::PluginDetails),
        _ => None,
    }
}

fn group_uses_rust(group: ExploreGroup, settings: &Value) -> bool {
    if let Ok(global) = std::env::var("MOSSDL_EXPLORE_BACKEND") {
        if global.eq_ignore_ascii_case("rust") {
            return true;
        }
        if global.eq_ignore_ascii_case("python") {
            return false;
        }
    }
    let (env_key, setting_key) = match group {
        ExploreGroup::Simple => ("MOSSDL_EXPLORE_SIMPLE", "exploreBackendSimple"),
        ExploreGroup::Browse => ("MOSSDL_EXPLORE_BROWSE", "exploreBackendBrowse"),
        ExploreGroup::PageWindow => ("MOSSDL_EXPLORE_PAGE_WINDOW", "exploreBackendPageWindow"),
        ExploreGroup::PluginDetails => ("MOSSDL_EXPLORE_PLUGIN_DETAILS", "exploreBackendPluginDetails"),
    };
    if let Ok(ov) = std::env::var(env_key) {
        return ov.eq_ignore_ascii_case("rust");
    }
    settings
        .pointer(&format!("/general/{setting_key}"))
        .and_then(Value::as_str)
        .is_some_and(|v| v.eq_ignore_ascii_case("rust"))
}

impl RustControlPlane {
    fn get_or_init_explore(&self, store: Arc<RustTaskStore>) -> Arc<ExploreRuntime> {
        self.explore
            .get_or_init(|| {
                let data_dir = self.data_dir().to_path_buf();
                let events = self.events();
                let dev_log = self.dev_log();
                let secrets = Arc::clone(&self.secrets);
                let vpn = self.direct.vpn_probe();
                let direct_path = self.direct.path.get().cloned();
                let direct_log = self.direct.dev_log.get().cloned();
                // Dedicated helper invoker backed by a lightweight RustDirectTransferHost handle.
                let helper_host = Arc::new(RustDirectTransferHost::default());
                if let Some(p) = direct_path {
                    let _ = helper_host.path.set(p);
                }
                if let Some(l) = direct_log {
                    let _ = helper_host.dev_log.set(l);
                }
                let core_rpc = Arc::new(move |method: &str, params: Value, timeout_ms: u64| {
                    helper_host.call_core_rpc(method, params, timeout_ms)
                });
                let deps: Arc<dyn ExploreHostDeps> = Arc::new(ControlPlaneExploreDeps {
                    data_dir,
                    store,
                    events,
                    dev_log,
                    secrets,
                    vpn,
                    core_rpc,
                });
                ExploreRuntime::new(deps)
            })
            .clone()
    }

    pub(super) fn try_handle_explore(
        &self,
        method: &str,
        params: &Value,
    ) -> Result<Option<RouteDecision>, String> {
        let Some(group) = classify_explore_method(method) else {
            return Ok(None);
        };
        let Some(store) = self.store()? else {
            return Ok(None);
        };
        let settings = store.get_settings().unwrap_or_else(|_| json!({}));
        if !group_uses_rust(group, &settings) {
            return Ok(None);
        }

        // Reuse `link_text::extract` directly for `urls_extract` (single source of truth).
        if method == "urls_extract" {
            let text = params.get("text").and_then(Value::as_str).unwrap_or("");
            let urls = super::link_text::extract(text);
            return Ok(Some(RouteDecision::Handled(json!({ "urls": urls }))));
        }

        let runtime = self.get_or_init_explore(Arc::clone(&store));
        let outcome = match method {
            "import_links_from_text" => {
                // Keep `.ef2` / `.url` shortcut parsing on Python until ported; plain text uses link_text.
                let text = params.get("text").and_then(Value::as_str).unwrap_or("");
                if text.contains("[InternetShortcut]") || text.contains("<\r\n") || text.contains("<\n") {
                    ExploreOutcome::fallback("shortcut_or_ef2_format")
                } else {
                    let urls = super::link_text::extract(text);
                    ExploreOutcome::Handled(json!({ "kind": "text", "urls": urls }))
                }
            }
            "hosts_refusing" => {
                let hosts: Vec<String> = params
                    .get("hosts")
                    .and_then(Value::as_array)
                    .map(|a| a.iter().filter_map(|v| v.as_str().map(str::to_string)).collect())
                    .unwrap_or_default();
                ExploreOutcome::Handled(simple::hosts_refusing(runtime.deps.as_ref(), &hosts))
            }
            "favicons_get" => {
                let hosts: Vec<String> = params
                    .get("hosts")
                    .and_then(Value::as_array)
                    .map(|a| a.iter().filter_map(|v| v.as_str().map(str::to_string)).collect())
                    .unwrap_or_default();
                explore_tokio_rt().block_on(runtime.favicons.get_many_with_pending(&hosts))?
            }
            "probe_links" => simple::probe_links(runtime.deps.as_ref(), params)?,
            "shortlink_catalog" => ExploreOutcome::Handled(shortlink::shortlink_catalog()),
            "shortlink_list_supported_hosts" => ExploreOutcome::Handled(shortlink::shortlink_list_supported_hosts()),
            "shortlink_bypass_vip_config" => ExploreOutcome::Handled(shortlink::shortlink_bypass_vip_config(params)),
            "list_shortlink_chain" => {
                let task_id = params
                    .get("task_id")
                    .and_then(Value::as_str)
                    .ok_or_else(|| "task_id is required".to_string())?;
                let rows = store.rows(
                    "SELECT * FROM shortlink_chains WHERE task_id=?1 ORDER BY hop",
                    task_id,
                )?;
                ExploreOutcome::Handled(Value::Array(rows))
            }
            "shortlink_resolve" | "shortlink_resolve_recursive" => {
                let sp = ShortlinkParams::from_value(params)?;
                explore_tokio_rt().block_on(shortlink::resolve_rpc(&runtime, sp))
            }
            "crawl_page_matrix" => {
                let opts = CrawlOptions::from_value(params, &settings)?;
                explore_tokio_rt().block_on(crawl::crawl_page_matrix(&runtime, opts))
            }
            "explore_search_cancel" => {
                let id = params.get("explore_progress_id").and_then(Value::as_str).unwrap_or("");
                ExploreOutcome::Handled(search::cancel_search(&runtime, id))
            }
            "follow_download" => {
                let opts = FollowOptions::from_value(params)?;
                explore_tokio_rt().block_on(follower::follow_download(&runtime, opts))
            }
            "page_window_open" => {
                let url = params.get("url").and_then(Value::as_str).unwrap_or("");
                let referer = params.get("source_url").and_then(Value::as_str).unwrap_or("");
                runtime.page_windows.open(url, referer)
            }
            "page_window_look" => {
                let sid = params.get("session").and_then(Value::as_str).unwrap_or("");
                let known = params.get("known").and_then(Value::as_u64).unwrap_or(0);
                ExploreOutcome::Handled(runtime.page_windows.look(sid, known))
            }
            "page_window_do" => {
                let sid = params.get("session").and_then(Value::as_str).unwrap_or("");
                let act = params.get("action").and_then(Value::as_str).unwrap_or("");
                let ver = params.get("version").and_then(Value::as_u64).unwrap_or(0);
                let x = params.get("x").and_then(Value::as_f64).unwrap_or(0.0);
                let y = params.get("y").and_then(Value::as_f64).unwrap_or(0.0);
                let by = params.get("by").and_then(Value::as_f64).unwrap_or(0.0);
                ExploreOutcome::Handled(runtime.page_windows.do_action(sid, act, ver, x, y, by))
            }
            "grabber_expand_url" => {
                let url = params.get("url").and_then(Value::as_str).unwrap_or("");
                explore_tokio_rt().block_on(extractors::grabber_expand_url(&runtime, url))
            }
            "enumerate" => {
                let url = params.get("url").and_then(Value::as_str).unwrap_or("");
                explore_tokio_rt().block_on(extractors::enumerate(&runtime, url))
            }
            "explore_file_details" => runtime.file_details.request_details(params),
            _ => return Ok(None),
        };

        match outcome {
            ExploreOutcome::Handled(val) => Ok(Some(RouteDecision::Handled(val))),
            ExploreOutcome::FallbackToPython { reason } => {
                self.dev_log().record(
                    "INFO",
                    "control_plane",
                    "explore:fallback",
                    &reason,
                    None,
                    None,
                    None,
                    Some(json!({ "method": method })),
                    None,
                );
                Ok(Some(RouteDecision::ForwardToPython {
                    reason: "explore_fallback_python",
                }))
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::control_plane::router::RustControlPlane;

    fn test_cp() -> (PathBuf, RustControlPlane) {
        let dir = std::env::temp_dir().join(format!(
            "mossdl-cp-explore-{}",
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap_or_default()
                .as_nanos()
        ));
        let _ = std::fs::create_dir_all(&dir);
        let db = dir.join("downloads.sqlite3");
        let _ = RustTaskStore::open_or_bootstrap(&db).unwrap();
        let emitter = Arc::new(|_: &str, _: Value| {});
        let cnl = Arc::new(|_: crate::cnl::server::CnlBatch| {});
        let cp = RustControlPlane::new_with_cnl_port(dir.clone(), 0, emitter, cnl);
        (dir, cp)
    }

    #[test]
    fn explore_defaults_to_rust_for_simple_only_and_respects_overrides() {
        let (dir, cp) = test_cp();
        // Simple defaults to "rust" in settings_schema.json.
        let res = cp
            .try_handle_native("urls_extract", &json!({ "text": "Check (https://example.com/a.zip)." }), false)
            .unwrap();
        match res {
            RouteDecision::Handled(v) => {
                assert_eq!(v["urls"], json!(["https://example.com/a.zip"]));
            }
            other => panic!("expected Handled, got {other:?}"),
        }

        // Browse defaults to "python" until its remaining steps are done; it can be turned on.
        let by_default = cp.try_handle_native("shortlink_catalog", &json!({}), false).unwrap();
        assert!(matches!(by_default, RouteDecision::ForwardToPython { .. }));
        cp.store()
            .unwrap()
            .unwrap()
            .update_settings(&json!({ "general": { "exploreBackendBrowse": "rust" } }))
            .unwrap();

        // Catalog & cancel work natively under Browse = rust.
        let cat = cp.try_handle_native("shortlink_catalog", &json!({}), false).unwrap();
        match cat {
            RouteDecision::Handled(v) => assert!(v["count"].as_u64().unwrap() > 100),
            other => panic!("expected Handled, got {other:?}"),
        }
        let cancel = cp
            .try_handle_native("explore_search_cancel", &json!({ "explore_progress_id": "none" }), false)
            .unwrap();
        assert_eq!(cancel, RouteDecision::Handled(json!({ "cancelled": false })));

        // PageWindow still defaults to "python" -> forwards cleanly.
        let pw = cp
            .try_handle_native("page_window_look", &json!({ "session": "s1", "known": 0 }), false)
            .unwrap();
        assert!(matches!(pw, RouteDecision::ForwardToPython { .. }));

        // Setting exploreBackendSimple = "python" switches urls_extract back to Python immediately.
        cp.store()
            .unwrap()
            .unwrap()
            .update_settings(&json!({ "general": { "exploreBackendSimple": "python" } }))
            .unwrap();
        let py = cp
            .try_handle_native("urls_extract", &json!({ "text": "https://example.com/a.zip" }), false)
            .unwrap();
        assert!(matches!(py, RouteDecision::ForwardToPython { .. }));

        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn explore_keychain_domain_auth_shortlink_chains_and_host_cooldowns() {
        let (dir, cp) = test_cp();
        let store = cp.store().unwrap().unwrap();
        let rt = cp.get_or_init_explore(Arc::clone(&store));

        // 1. Keychain domain auth shares exact `provider-secrets/explore:<host>` key with Python.
        rt.deps
            .save_domain_auth(
                "member.example",
                &SavedDomainAuth {
                    username: "alice".into(),
                    password: "secret".into(),
                    cookies: "sid=xyz".into(),
                },
            )
            .unwrap();
        let loaded = rt.deps.load_domain_auth("member.example").unwrap();
        assert_eq!(loaded.username, "alice");
        assert_eq!(loaded.password, "secret");
        assert_eq!(loaded.cookies, "sid=xyz");
        let raw = cp.secrets.provider_secrets("explore:member.example").unwrap();
        assert_eq!(raw["username"], "alice");

        // 2. Shortlink chains persist to SQLite `shortlink_chains` and match `list_shortlink_chain`.
        store
            .change(
                "INSERT INTO tasks(id,source_url,destination,display_name,state) VALUES (?1,?2,?3,?4,?5)",
                &[&"task-sl-1", &"https://short.example/a", &dir.to_string_lossy().as_ref(), &"final.zip", &"queued"],
            )
            .unwrap();
        rt.deps.record_shortlink_chain(
            Some("task-sl-1"),
            "https://short.example/a",
            "https://files.example/final.zip",
            &json!([
                { "from_url": "https://short.example/a", "to_url": "https://files.example/final.zip", "strategy": "http_302" }
            ]),
        );
        let chain = cp
            .try_handle_native("list_shortlink_chain", &json!({ "task_id": "task-sl-1" }), false)
            .unwrap();
        match chain {
            RouteDecision::Handled(Value::Array(rows)) => {
                assert_eq!(rows.len(), 1);
                assert_eq!(rows[0]["host"], "files.example");
                assert_eq!(rows[0]["state"], "resolved");
            }
            other => panic!("expected 1-row chain, got {other:?}"),
        }

        // 3. Host cooldowns from `host_concurrency_profiles` show up in `hosts_refusing`.
        let future_ts = now_secs() + 120.0;
        store
            .change(
                "INSERT INTO host_concurrency_profiles(host, cooldown_until, updated_at) VALUES (?1, ?2, ?3)",
                &[&"cool.example", &future_ts, &now_secs()],
            )
            .unwrap();
        let refused = cp
            .try_handle_native("hosts_refusing", &json!({ "hosts": ["cool.example", "ok.example"] }), false)
            .unwrap();
        match refused {
            RouteDecision::Handled(v) => {
                assert_eq!(v["cool.example"]["why"], "cooldown");
                assert!(v["cool.example"]["until"].as_f64().unwrap() > now_secs());
                assert!(v.get("ok.example").is_none());
            }
            other => panic!("expected Handled, got {other:?}"),
        }

        let _ = std::fs::remove_dir_all(&dir);
    }
}

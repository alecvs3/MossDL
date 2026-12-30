//! Native Rust plugin & media intake bridge for `control-plane`.
//!
//! Routes matched plugin URLs to `mossdl-plugins` (`recipe.jsonc` / `rquickjs`)
//! and `media_low_cost` ahead of Python while preserving route/VPN policy and
//! structured fallback telemetry (`AGENTS.md` #5).

use crate::control_plane::plugin_matcher::{PluginIndexMatcher, UrlMatchOutcome};
use crate::control_plane::router::RouteDecision;
use crate::media_low_cost::router::MediaRouter;
use crate::media_low_cost::MediaTier;
use mossdl_plugins::http::{LiveHttpClient, PluginHttpClient};
use super::direct_transfer::link::{FindRequest, FoundLink, NoLink};
use super::direct_url::sanitize_filename;
use mossdl_plugins::browser_bridge;
use mossdl_plugins::{BrowserHooks, PluginEngine, PluginItem, PluginOutcome, ResolveContext};
use serde_json::{json, Value};
use std::path::PathBuf;
use std::sync::{Arc, OnceLock};

fn matcher() -> Option<&'static PluginIndexMatcher> {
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

static INSTALLED_PLUGINS: OnceLock<PathBuf> = OnceLock::new();

/// The folder the installer put the plugins in. Only the shell knows it: it differs per system.
pub(super) fn set_plugins_dir(dir: PathBuf) {
    if let Err(dir) = INSTALLED_PLUGINS.set(dir) {
        if INSTALLED_PLUGINS.get() != Some(&dir) {
            eprintln!("[PluginIntake] plugins folder already set; ignoring {}", dir.display());
        }
    }
}

fn default_plugins_root() -> Option<PathBuf> {
    if let Some(dir) = INSTALLED_PLUGINS.get().filter(|dir| dir.is_dir()) {
        return Some(dir.clone());
    }
    if let Ok(env_dir) = std::env::var("MOSSDL_PLUGINS_DIR") {
        let p = PathBuf::from(env_dir);
        if p.is_dir() {
            return Some(p);
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        for anc in exe.ancestors().skip(1) {
            let cand = anc.join("plugins");
            if cand.join("plugins_index.json").is_file() {
                return Some(cand);
            }
        }
    }
    let dev = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../plugins");
    if dev.join("plugins_index.json").is_file() {
        return Some(dev);
    }
    None
}

fn shared_http() -> Arc<dyn PluginHttpClient> {
    static CLIENT: OnceLock<Arc<LiveHttpClient>> = OnceLock::new();
    CLIENT
        .get_or_init(|| Arc::new(LiveHttpClient::new()))
        .clone()
}

/// Why a plugin's answer was not used, for the log.
fn reason_of(outcome: &PluginOutcome) -> String {
    match outcome {
        PluginOutcome::Items { items } => format!("{} items", items.len()),
        PluginOutcome::FallbackToPython { reason, .. } => format!("fallback: {reason}"),
        PluginOutcome::NeedsCaptcha { kind, reason, .. } => format!("needs captcha ({kind}): {reason}"),
        PluginOutcome::NeedsUser { kind, message, .. } => format!("needs user ({kind}): {message}"),
        PluginOutcome::NotFound { message, .. } => format!("not found: {message}"),
        PluginOutcome::RateLimited { message, .. } => format!("rate limited: {message}"),
        PluginOutcome::ProviderMappedError { category, message, .. } => format!("{category}: {message}"),
        PluginOutcome::Metadata { .. } => "metadata only".into(),
    }
}

pub(crate) enum SignIn {
    /// Its plugin asks the site.
    Plugin,
    Never,
    /// No built-in plugin has this name.
    Unknown,
}

pub(crate) fn signs_in(plugin_id: &str) -> SignIn {
    match manifests().iter().find(|m| m["id"] == plugin_id) {
        None => SignIn::Unknown,
        Some(m) if !m["hooks"]["authenticate"].is_null() || m["operations"].as_array().is_some_and(|o| o.iter().any(|o| o == "authenticate")) => SignIn::Plugin,
        Some(_) => SignIn::Never,
    }
}

/// What every built-in plugin says about itself.
pub(crate) fn manifests() -> &'static [serde_json::Value] {
    static ALL: OnceLock<Vec<serde_json::Value>> = OnceLock::new();
    ALL.get_or_init(|| {
        let mut index: serde_json::Value = serde_json::from_str(include_str!("../../../../../plugins/plugins_index.json")).expect("the index was built with the app");
        let plugins = index["plugins"].as_array_mut().map(std::mem::take).unwrap_or_default();
        plugins.into_iter().map(|mut plugin| plugin["manifest"].take()).collect()
    })
}

/// Whether Rust can find the file behind this page by itself.
pub(crate) fn has_native_plugin(url: &str) -> bool {
    native_plugin(url).is_ok()
}

/// Which plugin a page belongs to.
pub(crate) fn plugin_of(url: &str) -> Option<String> {
    match matcher()?.match_url(url) {
        UrlMatchOutcome::MatchedPlugin { plugin_id, .. } => Some(plugin_id),
        _ => None,
    }
}

/// These sites are left to yt-dlp and gallery-dl, as in `engine/extractor_index.py`.
const LEFT_TO_MEDIA: &[&str] = &[
    "bandcamp", "twitch", "tiktok", "twitter", "pinterest", "flickr", "imgur", "dailymotion", "odysee", "rumble", "vsco", "clyp_it", "whyp_it", "streamable",
];

/// The plugin that takes a link by its address alone.
pub(super) struct Taker {
    pub id: String,
    pub name: String,
    pub is_folder: bool,
}

/// Who takes this link, without asking the site. The error says why only the engine can tell.
pub(super) fn taker(url: &str) -> Result<Option<Taker>, &'static str> {
    let m = matcher().ok_or("plugin_index_unreadable")?;
    let id = match m.match_url(url) {
        UrlMatchOutcome::MatchedPlugin { plugin_id, .. } if !LEFT_TO_MEDIA.contains(&plugin_id.as_str()) => plugin_id,
        UrlMatchOutcome::DeferToPython { reason } => return Err(reason),
        _ => return Ok(None),
    };
    let manifest = manifests().iter().find(|manifest| manifest["id"] == id.as_str()).ok_or("plugin_index_unreadable")?;
    let folders = &manifest["capabilities"];
    let folders = folders["folders"] == true || folders.as_array().is_some_and(|all| all.iter().any(|one| one == "folders"));
    let lists = !manifest["hooks"]["enumerate"].is_null() || !manifest["operations"]["enumerate"].is_null();
    Ok(Some(Taker { name: m.display_name(&id).to_owned(), is_folder: folders && lists, id }))
}

/// The native plugin for a page and its folder, or why there is none.
fn native_plugin(url: &str) -> Result<(String, PluginEngine, String), String> {
    let UrlMatchOutcome::MatchedPlugin { plugin_id, dir } = matcher().ok_or("plugin index unreadable")?.match_url(url) else {
        return Err("no plugin".into());
    };
    let engine = PluginEngine::new(default_plugins_root().ok_or("plugins folder missing")?, shared_http());
    let folder = [&plugin_id, &dir].into_iter().find(|key| engine.has_native_plugin(key)).ok_or("no native plugin")?.clone();
    Ok((plugin_id, engine, folder))
}

fn as_link(plugin_id: &str, item: &PluginItem) -> Result<FoundLink, String> {
    // Such a file needs decrypting on the way, which this path does not do.
    if let Some(key) = item.metadata.keys().find(|key| key.contains("encrypt") || key.contains("key")) {
        return Err(format!("the file needs more than a download ({key})"));
    }
    Ok(FoundLink {
        provider: plugin_id.to_owned(),
        url: item.direct_url.clone().ok_or("no direct link")?,
        filename: sanitize_filename(&item.filename),
        size: item.size,
        accept_ranges: item.accept_ranges,
        headers: item.headers.iter()
            .filter(|(name, _)| !matches!(name.to_ascii_lowercase().as_str(), "range" | "host" | "content-length" | "accept-encoding" | "connection"))
            .map(|(name, value)| (name.clone(), value.clone()))
            .collect(),
    })
}

/// Find the file behind a page, with the browser when the plugin asks for it.
pub(super) fn find_link(req: FindRequest) -> Result<FoundLink, NoLink> {
    let (plugin_id, engine, folder) = native_plugin(&req.url).map_err(NoLink::Engine)?;
    let mut ctx = ResolveContext::new("resolve");
    (ctx.task_id, ctx.proxy_url, ctx.route_key, ctx.browser) = (req.task_id, req.proxy, req.route_key, req.hooks);
    let mut outcome = engine.execute(&folder, &req.url, ctx.clone());
    // A check now and then never ends; a new private session usually gets through.
    if matches!(outcome, PluginOutcome::NeedsCaptcha { .. } | PluginOutcome::NeedsUser { .. }) && !ctx.browser.cancel.is_cancelled() {
        if let Some(stage) = &ctx.browser.stage {
            stage("solver_retry", json!({ "reason": reason_of(&outcome) }));
        }
        outcome = engine.execute(&folder, &req.url, ctx);
    }
    match outcome {
        PluginOutcome::Items { items } if items.len() == 1 => as_link(&plugin_id, &items[0]).map_err(NoLink::Engine),
        PluginOutcome::NotFound { message, .. } => Err(NoLink::Failed(message)),
        PluginOutcome::ProviderMappedError { category, message, .. } if category == "file_refused" => Err(NoLink::Failed(message)),
        other => Err(NoLink::Engine(reason_of(&other))),
    }
}

pub(crate) enum NativeResolveOutcome {
    Resolved(crate::orchestrator::link_cache::EphemeralResolvedLink),
    Failed(String),
    FallbackToPython(String),
}

/// Try resolving a task URL natively via `mossdl-plugins` ahead of waking Python.
/// Respects `plugin_health` / disabled plugins and returns explicit fallback reasons (`AGENTS.md` #5).
pub(crate) fn try_resolve_for_orchestrator(
    store: &crate::control_plane::store::RustTaskStore,
    task_id: &str,
    url: &str,
    proxy_url: Option<&str>,
    route_key: &str,
    hooks: BrowserHooks,
) -> NativeResolveOutcome {
    let Some(plugin_id) = plugin_of(url) else {
        return NativeResolveOutcome::FallbackToPython("no_matching_rust_plugin".into());
    };
    match store.plugin_needs_engine(&plugin_id) {
        Ok(Some(why)) => {
            return NativeResolveOutcome::FallbackToPython(format!("plugin_needs_engine:{why}"));
        }
        Err(err) => {
            return NativeResolveOutcome::FallbackToPython(format!("plugin_health_check_error:{err}"));
        }
        Ok(None) => {}
    }
    let req = FindRequest {
        url: url.to_string(),
        task_id: Some(task_id.to_string()),
        proxy: proxy_url.map(String::from),
        route_key: route_key.to_string(),
        hooks,
    };
    match find_link(req) {
        Ok(found) => {
            if let Err(why) = super::direct_transfer::link::usable(&found) {
                return NativeResolveOutcome::FallbackToPython(format!(
                    "link_not_usable_natively:{why}"
                ));
            }
            NativeResolveOutcome::Resolved(
                crate::orchestrator::link_cache::EphemeralResolvedLink {
                    direct_url: found.url,
                    filename: found.filename,
                    size: found.size,
                    accept_ranges: found.accept_ranges,
                    headers: found.headers.into_iter().collect(),
                    cookies: std::collections::HashMap::new(),
                    provider: found.provider,
                    checksum: None,
                    cached_at: std::time::Instant::now(),
                },
            )
        }
        Err(NoLink::Failed(msg)) => NativeResolveOutcome::Failed(msg),
        Err(NoLink::Stopped(msg)) => {
            NativeResolveOutcome::FallbackToPython(format!("stopped:{msg}"))
        }
        Err(NoLink::Engine(reason)) => NativeResolveOutcome::FallbackToPython(reason),
    }
}

/// What can be said about a page while it is being added, without opening the browser.
pub(super) enum Quick {
    Found(FoundLink),
    /// One file, but a browser has to open the page. That waits for the start.
    Later { provider: String },
}

pub(super) fn quick_look(url: &str, proxy_url: Option<&str>, route_key: &str) -> Result<Quick, String> {
    let (plugin_id, engine, folder) = native_plugin(url)?;
    let mut ctx = ResolveContext::new("resolve");
    (ctx.proxy_url, ctx.route_key, ctx.browser.off) = (proxy_url.map(String::from), route_key.to_owned(), true);
    match engine.execute(&folder, url, ctx) {
        PluginOutcome::Items { items } if items.len() == 1 => as_link(&plugin_id, &items[0]).map(Quick::Found),
        PluginOutcome::NeedsCaptcha { .. } | PluginOutcome::NeedsUser { .. } if browser_bridge::available() => Ok(Quick::Later { provider: plugin_id }),
        other => Err(reason_of(&other)),
    }
}

/// What the Add window shows: `IntakeAnalysis` in `src/api.ts`. The direct address and its cookies stay here.
fn answer(url: &str, plugin_id: &str, name: &str, items: &[PluginItem]) -> Value {
    let mut found = json!({ "url": url, "kind": "folder", "provider_id": plugin_id, "provider_name": name });
    if let [file] = items {
        found["kind"] = json!("file");
        found["file"] = json!({ "name": file.filename, "size": file.size, "mime": null });
    }
    found
}

/// Try handling `inspect_url` or `intake_analyze` natively via `mossdl-plugins` or `media_low_cost`.
/// Returns `Some(RouteDecision::Handled(..))` if resolved natively, or `None` to defer to Python.
pub(super) fn try_native_plugin_intake(
    method: &str,
    url: &str,
    proxy_url: Option<&str>,
    route_key: &str,
    hooks: BrowserHooks,
    found: &dyn Fn(FoundLink),
    log: &dyn Fn(&str),
) -> Option<RouteDecision> {
    if !matches!(method, "inspect_url" | "intake_analyze") {
        return None;
    }
    let m = matcher()?;
    let UrlMatchOutcome::MatchedPlugin { plugin_id, dir } = m.match_url(url) else {
        // Also check media_low_cost Tier 1 fast classifier for direct HLS/DASH/Reddit/Imgur.
        let decision = MediaRouter::default().route_url(url, proxy_url);
        if decision.selected_tier == MediaTier::Tier1RustFast && method == "inspect_url" {
            return Some(RouteDecision::Handled(json!({
                "provider_id": "media",
                "display_name": "Media (Rust Fast-Path)",
                "ui_mode": "download",
                "media_tier": "tier1_rust_fast",
                "capabilities": {"http": true, "ranges": true, "resolve": true, "enumerate": false},
                "hooks": {"resolve": true, "metadata": false, "enumerate": false, "refresh": false, "authenticate": false}
            })));
        }
        return None;
    };

    let Some(plugins_root) = default_plugins_root() else {
        log(&format!("{plugin_id}: plugins folder missing"));
        return None;
    };
    let engine = PluginEngine::new(plugins_root, shared_http());
    let name = m.display_name(&plugin_id);
    let folder_key = if engine.has_native_plugin(&plugin_id) {
        plugin_id.as_str()
    } else if engine.has_native_plugin(&dir) {
        dir.as_str()
    } else {
        return None;
    };

    if method == "inspect_url" {
        return Some(RouteDecision::Handled(json!({
            "provider_id": plugin_id,
            "display_name": name,
            "ui_mode": "download",
            "native_rust_plugin": true,
            "capabilities": {"http": true, "ranges": true, "refresh": true, "enumerate": false, "resolve": true},
            "hooks": {"resolve": true, "metadata": false, "enumerate": false, "refresh": true, "authenticate": false}
        })));
    }

    let mut ctx = ResolveContext::new("resolve");
    ctx.proxy_url = proxy_url.map(String::from);
    ctx.route_key = route_key.to_string();
    ctx.browser = hooks;

    match engine.execute(folder_key, url, ctx) {
        PluginOutcome::Items { items } if !items.is_empty() => {
            let first = &items[0];
            if items.len() == 1 {
                match as_link(&plugin_id, first) {
                    Ok(link) => found(link),
                    Err(why) => log(&format!("{plugin_id}: {why}")),
                }
            }
            Some(RouteDecision::Handled(answer(url, &plugin_id, name, &items)))
        }
        unused => {
            log(&format!("{plugin_id}: {}", reason_of(&unused)));
            None
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn inspect_url_handles_migrated_pilot_plugins_natively() {
        for (url, expected_id) in [
            ("https://pixeldrain.com/u/QMMLJjmb", "pixeldrain"),
            ("https://files.catbox.moe/ph41ul.png", "catbox"),
            ("https://gofile.io/d/pZLspCZv", "gofile"),
            ("https://modrinth.com/mod/sodium", "modrinth"),
            ("https://huggingface.co/hf-internal-testing/tiny-random-gpt2/blob/main/config.json", "huggingface"),
        ] {
            let res = try_native_plugin_intake("inspect_url", url, None, "direct", BrowserHooks::default(), &|_| {}, &|_| {})
                .unwrap_or_else(|| panic!("expected native handle for {url}"));
            match res {
                RouteDecision::Handled(val) => {
                    assert_eq!(val["provider_id"].as_str(), Some(expected_id));
                    assert_eq!(val["native_rust_plugin"].as_bool(), Some(true));
                }
                other => panic!("expected Handled, got {other:?}"),
            }
        }
    }

    #[test]
    fn the_answer_uses_known_kinds_and_keeps_cookies_out() {
        let item = |name: &str| -> PluginItem {
            serde_json::from_value(json!({ "provider": "gofile", "source_url": "https://gofile.io/d/a", "filename": name, "size": 5,
                "direct_url": "https://store.test/secret", "headers": { "Cookie": "token=secret" }, "accept_ranges": true })).unwrap()
        };
        let one = answer("https://gofile.io/d/a", "gofile", "Gofile", &[item("a.zip")]);
        assert_eq!(one, json!({ "url": "https://gofile.io/d/a", "kind": "file", "provider_id": "gofile", "provider_name": "Gofile",
            "file": { "name": "a.zip", "size": 5, "mime": null } }));
        let many = answer("https://gofile.io/d/a", "gofile", "Gofile", &[item("a.zip"), item("b.zip")]);
        assert_eq!(many["kind"], "folder");
        assert!(!many.to_string().contains("secret"));
        assert_eq!(matcher().unwrap().display_name("akirabox"), "AkiraBox");
    }

    #[test]
    fn native_compiled_mega_and_unknown_url_routing() {
        let mega = try_native_plugin_intake("inspect_url", "https://mega.nz/file/AbCdEf#key123", None, "direct", BrowserHooks::default(), &|_| {}, &|_| {})
            .expect("mega should now be handled natively");
        assert!(matches!(mega, RouteDecision::Handled(v) if v["provider_id"] == "mega"));

        let unknown = try_native_plugin_intake("inspect_url", "https://unknown-example-site.invalid/page", None, "direct", BrowserHooks::default(), &|_| {}, &|_| {});
        assert!(unknown.is_none());
    }
}

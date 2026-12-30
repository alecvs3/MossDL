use super::direct_names as names;
use super::link::usable;
use crate::control_plane::dev_log::DevLogSink;
use crate::control_plane::direct_url::percent_decode;
use crate::control_plane::plugin_intake::{plugin_of, quick_look, Quick};
use super::{may_go_direct, resolve_route, ResolvedRoute, RouteCheck, DirectProbeMeta, RouteDecision, RustDirectTransferHost, RustTaskStore};
use crate::control_plane::plugin_matcher::{PluginIndexMatcher, UrlMatchOutcome};
use mossdl_plugins::browser_bridge::{RouteGate, StageSink};
use mossdl_plugins::BrowserHooks;
use serde_json::{json, Value};
use std::{path::PathBuf, sync::{Arc, OnceLock}, time::Duration};
use url::Url;
pub(super) fn candidate(url: &str) -> bool {
    static MATCHER: OnceLock<Result<PluginIndexMatcher, String>> = OnceLock::new();
    let matcher = MATCHER.get_or_init(|| {
        PluginIndexMatcher::from_json_str(include_str!("../../../../../plugins/plugins_index.json"))
    });
    let Ok(u) = Url::parse(url) else { return false };
    matches!(matcher,Ok(m) if matches!(m.match_url(url),UrlMatchOutcome::GenericDirectCandidate{..}))
        && u.username().is_empty()
        && u.password().is_none()
        && file_name(u.path().rsplit('/').next().unwrap_or_default())
}

// Restrict the fast path to plain files and whole archives, which the engine unpacks afterwards. Ambiguous pages,
// playlists and parts of a set need the provider, media, or archive pipeline.
pub(super) fn file_name(name: &str) -> bool {
    !name.contains(['/', '\\', ':', '<', '>', '"', '|', '?', '*'])
        && !name.chars().any(char::is_control)
        && !names::is_volume(name)
        && (names::is_archive(name) || matches!(
            name.rsplit_once('.')
                .map(|(_, e)| e.to_ascii_lowercase())
                .as_deref(),
            Some(
                "bin"
                    | "iso"
                    | "exe"
                    | "dmg"
                    | "msi"
                    | "deb"
                    | "rpm"
                    | "appimage"
                    | "apk"
                    | "pdf"
                    | "epub"
                    | "txt"
                    | "csv"
                    | "json"
                    | "xml"
                    | "doc"
                    | "docx"
                    | "xls"
                    | "xlsx"
                    | "ppt"
                    | "pptx"
                    | "jpg"
                    | "jpeg"
                    | "webp"
                    | "png"
                    | "gif"
                    | "svg"
                    | "avif"
                    | "flac"
                    | "wav"
                    | "mp3"
                    | "mp4"
                    | "mkv"
                    | "webm"
                    | "mov"
                    | "ogg"
                    | "m4a"
                    | "dat"
                    | "img"
                    | "safetensors"
                    | "gguf"
            )
        ))
}

/// Someone waits for the answer in the Add window.
const INTAKE_BROWSER_LIMIT: Duration = Duration::from_secs(40);

type Show = Box<dyn Fn(&str, &Value) + Send + Sync>;

/// Keeps a browser step on the route the download was given, and writes down how far it got.
pub(crate) fn browser_hooks(route: &ResolvedRoute, up: &Arc<dyn Fn(&str) -> bool + Send + Sync>, sink: Option<Arc<DevLogSink>>, show: Option<Show>) -> BrowserHooks {
    let gate = (route.kind == "system_vpn" && route.vpn_off.is_none()).then(|| {
        let (up, profile) = (Arc::clone(up), route.profile_id.clone());
        RouteGate::new(move || up(&profile))
    });
    let stage: StageSink = Arc::new(move |name, details| {
        if let Some(show) = &show {
            show(name, &details);
        }
        if let Some(sink) = &sink {
            sink.record("INFO", "control_plane", "direct:browser", name, None, None, None, Some(details), None);
        }
    });
    BrowserHooks { gate, stage: Some(stage), ..BrowserHooks::default() }
}

const ADD_OPTIONS: &[&str] = &[
    "url", "destination", "display_name", "duplicate_strategy", "auto_extract", "package_subfolder",
    "subfolder_applied", "delete_archives_after_extract", "route_profile_id",
];

/// What the engine reads when it unpacks the file.
fn unpack_options(p: &Value) -> Value {
    let chosen = ["auto_extract", "package_subfolder", "delete_archives_after_extract"].into_iter();
    Value::Object(chosen.filter_map(|key| p[key].as_bool().map(|on| (key.to_owned(), json!(on)))).collect())
}

impl RustDirectTransferHost {
    /// Add a page whose file a plugin finds. `Err` says why Python has to take it.
    fn add_page(&self, store: &RustTaskStore, url: &str, p: &Value, route: &ResolvedRoute) -> Result<Value, String> {
        if p["duplicate_strategy"].as_str().is_some_and(|s| s != "skip") {
            return Err("custom duplicate strategy".into());
        }
        if let Some(key) = p.as_object().into_iter().flatten().map(|(key, _)| key).find(|key| !ADD_OPTIONS.contains(&key.as_str())) {
            return Err(format!("option {key}"));
        }
        let dir = PathBuf::from(p["destination"].as_str().unwrap_or_default());
        if !dir.is_absolute() {
            return Err("no destination".into());
        }
        let wanted = p["display_name"].as_str().filter(|name| !name.is_empty());
        if let Some(name) = wanted.filter(|name| names::is_volume(name)) {
            return Err(format!("{name} is one part of a set"));
        }
        // The Add window has usually just found the file.
        let look = match self.links.get(url, &route.profile_id) {
            Some(link) => Quick::Found(link),
            None => quick_look(url, route.proxy_url.as_deref(), &route.profile_id)?,
        };
        let (provider, name, size, item) = match look {
            Quick::Found(link) => {
                usable(&link)?;
                let ending = |name: &str| name.rsplit_once('.').map(|(_, end)| end.to_ascii_lowercase());
                let name = match wanted {
                    Some(name) if !names::safe(name) || ending(name) != ending(&link.filename) => return Err("custom file name".into()),
                    Some(name) => name.to_owned(),
                    None => link.filename.clone(),
                };
                if ["", ".part", ".part.ranges.json"].iter().any(|end| dir.join(format!("{name}{end}")).symlink_metadata().is_ok()) {
                    return Err("a file with this name exists".into());
                }
                let item = json!([{ "provider": link.provider, "source_url": url, "display_name": name, "relative_path": name,
                    "size": link.size, "metadata": { "accept_ranges": link.accept_ranges } }]);
                let (provider, size) = (link.provider.clone(), link.size);
                self.links.put(url, &route.profile_id, link);
                (provider, name, size, item)
            }
            Quick::Later { provider } => {
                let leaf = Url::parse(url).ok().and_then(|u| u.path_segments()?.rfind(|part| !part.is_empty()).map(percent_decode));
                let name = wanted.map(str::to_owned).or(leaf).unwrap_or_else(|| provider.clone());
                if names::is_volume(&name) {
                    return Err(format!("{name} is one part of a set"));
                }
                (provider, name, None, json!([]))
            }
        };
        store.add_native(url, &dir, &provider, &name, size, &item, &route.profile_id, &unpack_options(p))?.ok_or_else(|| "already in the list".into())
    }

    pub fn intake(
        &self,
        store: &RustTaskStore,
        method: &str,
        p: &Value,
    ) -> Result<RouteDecision, String> {
        let fallback = |reason: &'static str| {
            self.log(
                "DEBUG",
                "direct:intake",
                &format!("method='{method}' -> ForwardToPython (reason={reason})"),
                None,
                Some(json!({ "method": method, "reason": reason })),
            );
            Ok(RouteDecision::ForwardToPython { reason })
        };
        let url = p["url"].as_str().unwrap_or_default();
        let is_direct = candidate(url);
        let route = match resolve_route(store, &store.get_settings()?, p["route_profile_id"].as_str(), self.vpn())? {
            RouteCheck::Ready(r) => r,
            RouteCheck::Fallback(reason) => return fallback(reason),
            RouteCheck::Blocked(err) => return Err(err),
            RouteCheck::Held { reason, detail } => return Err(self.held(None, reason, &detail)),
        };
        if !is_direct {
            if let Some(plugin) = plugin_of(url) {
                if let Some(why) = store.plugin_needs_engine(&plugin)? {
                    return fallback(why);
                }
            }
            if matches!(method, "inspect_url" | "intake_analyze") {
                if !may_go_direct(&store.get_settings()?) {
                    self.verify_system_vpn_egress(&route)?;
                }
                if let Some(handled) = crate::control_plane::plugin_intake::try_native_plugin_intake(
                    method,
                    url,
                    route.proxy_url.as_deref(),
                    &route.profile_id,
                    BrowserHooks { limit: Some(INTAKE_BROWSER_LIMIT), ..browser_hooks(&route, &self.vpn().up, self.dev_log.get().cloned(), None) },
                    &|link| self.links.put(url, &route.profile_id, link),
                    &|why| self.log("INFO", "direct:plugin", &format!("[PLUGIN_NOT_USED] {why}"), None, Some(json!({ "method": method, "reason": why }))),
                ) {
                    return Ok(handled);
                }
            } else if method == "add_task" {
                if !may_go_direct(&store.get_settings()?) {
                    self.verify_system_vpn_egress(&route)?;
                }
                match self.add_page(store, url, p, &route) {
                    Ok(task) => return Ok(RouteDecision::Handled(task)),
                    Err(why) => self.log("INFO", "direct:plugin", &format!("[PLUGIN_NOT_USED] {why}"), None, Some(json!({ "method": method, "reason": why }))),
                }
            }
            return fallback("provider_or_non_file");
        }
        if p["duplicate_strategy"]
            .as_str()
            .is_some_and(|s| s != "skip")
        {
            return fallback("custom_duplicate_strategy");
        }
        if p.as_object().is_none_or(|o| o.keys().any(|key| !ADD_OPTIONS.contains(&key.as_str()))) {
            return fallback("advanced_task_options");
        }
        // When the normal connection is allowed, the start does this check and logs the outcome.
        if !may_go_direct(&store.get_settings()?) {
            self.verify_system_vpn_egress(&route)?;
        }
        let mut probe_params = json!({"url": url});
        if let Some(proxy) = route.proxy_url.as_deref() {
            probe_params["proxy"] = json!(proxy);
        }
        let Ok(rx) = self.request("probe", probe_params) else {
            return fallback("direct_core_unavailable");
        };
        let Ok(reply) = rx.recv_timeout(Duration::from_secs(15)) else {
            return fallback("direct_probe_timeout");
        };
        let Ok(mut meta) = serde_json::from_value::<DirectProbeMeta>(reply["result"].clone())
        else {
            return fallback("direct_probe_failed");
        };
        if !candidate(&meta.final_url)
            || !file_name(&meta.filename)
            || meta.content_type.as_ref().is_none_or(|ct| {
                let mime = ct.to_ascii_lowercase();
                mime.contains("mpegurl")
                    || mime.contains("dash+xml")
                    // An archive under another name would be left packed.
                    || !names::is_archive(&meta.filename)
                        && ["zip", "rar", "7z-compressed", "x-tar", "tar+"].iter().any(|kind| mime.contains(kind))
            })
        {
            return fallback("direct_unsupported_content");
        }
        if method == "inspect_url" {
            return Ok(RouteDecision::Handled(
                json!({"provider_id":"generic","display_name":"Direct links","ui_mode":"download","capabilities":{"http":true,"ftp":true,"ranges":true,"refresh":true,"enumerate":false,"resolve":true},"hooks":{"resolve":true,"metadata":false,"enumerate":false,"refresh":true,"authenticate":false}}),
            ));
        }
        if method == "intake_analyze" {
            return Ok(RouteDecision::Handled(
                json!({"url":url,"kind":"file","provider_id":"generic","file":{"name":meta.filename,"size":meta.size,"mime":meta.content_type}}),
            ));
        }
        if let Some(name) = p["display_name"].as_str().filter(|s| !s.is_empty()) {
            if !file_name(name) {
                return fallback("custom_filename");
            }
            meta.filename = name.to_owned();
        }
        let dir = PathBuf::from(p["destination"].as_str().unwrap_or_default());
        if !dir.is_absolute() {
            return fallback("direct_destination_or_policy");
        }
        match resolve_route(store, &store.get_settings()?, p["route_profile_id"].as_str(), self.vpn())? {
            RouteCheck::Ready(after)
                if after.profile_id == route.profile_id && after.proxy_url == route.proxy_url => {}
            RouteCheck::Ready(_) => return fallback("route_changed_during_probe"),
            RouteCheck::Fallback(reason) => return fallback(reason),
            RouteCheck::Blocked(err) => return Err(err),
            RouteCheck::Held { reason, detail } => return Err(self.held(None, reason, &detail)),
        }
        let path = dir.join(&meta.filename);
        if path.symlink_metadata().is_ok()
            || [".part", ".part.ranges.json"].iter().any(|suffix| {
                dir.join(format!("{}{suffix}", meta.filename))
                    .symlink_metadata()
                    .is_ok()
            })
        {
            return fallback("duplicate_destination");
        }
        match store.add_direct(url, &dir, &meta, &route.profile_id, &unpack_options(p))? {
            Some(task) => Ok(RouteDecision::Handled(task)),
            None => fallback("duplicate_task"),
        }
    }
}

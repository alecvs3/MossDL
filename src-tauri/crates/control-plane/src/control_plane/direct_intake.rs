use super::{may_go_direct, resolve_route, RouteCheck, DirectProbeMeta, RouteDecision, RustDirectTransferHost, RustTaskStore};
use crate::control_plane::plugin_matcher::{PluginIndexMatcher, UrlMatchOutcome};
use serde_json::{json, Value};
use std::{path::PathBuf, sync::OnceLock, time::Duration};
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

// Restrict the fast path to plain files. Ambiguous pages and compound formats
// need the provider, media, or archive pipeline.
pub(super) fn file_name(name: &str) -> bool {
    !name.contains(['/', '\\', ':', '<', '>', '"', '|', '?', '*'])
        && !name.chars().any(char::is_control)
        && matches!(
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
        )
}

impl RustDirectTransferHost {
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
        if !candidate(url) {
            return fallback("provider_or_non_file");
        }
        let route = match resolve_route(store, &store.get_settings()?, p["route_profile_id"].as_str(), self.vpn())? {
            RouteCheck::Ready(r) => r,
            RouteCheck::Fallback(reason) => return fallback(reason),
            RouteCheck::Blocked(err) => return Err(err),
            RouteCheck::Held { reason, detail } => return Err(self.held(None, reason, &detail)),
        };
        if p["duplicate_strategy"]
            .as_str()
            .is_some_and(|s| s != "skip")
        {
            return fallback("custom_duplicate_strategy");
        }
        if p.as_object().is_none_or(|o| {
            o.keys().any(|k| {
                !matches!(
                    k.as_str(),
                    "url"
                        | "destination"
                        | "display_name"
                        | "duplicate_strategy"
                        | "auto_extract"
                        | "package_subfolder"
                        | "subfolder_applied"
                        | "delete_archives_after_extract"
                        | "route_profile_id"
                )
            })
        }) {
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
                    || mime.contains("zip")
                    || mime.contains("rar")
                    || mime.contains("7z-compressed")
                    || mime.contains("x-tar")
                    || mime.contains("tar+")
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
        match store.add_direct(url, &dir, &meta, &route.profile_id)? {
            Some(task) => Ok(RouteDecision::Handled(task)),
            None => fallback("duplicate_task"),
        }
    }
}

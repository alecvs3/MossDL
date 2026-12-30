//! Wave 7 Rust shortlink resolver (`shortlink_resolve`, `shortlink_resolve_recursive`,
//! `shortlink_catalog`, `shortlink_list_supported_hosts`, `shortlink_bypass_vip_config`).

pub mod decode;

use std::collections::{BTreeMap, HashSet};
use std::sync::{Mutex, OnceLock};

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use url::Url;

use crate::follower::{self, FollowOptions};
use crate::host_deps::{ExploreOutcome, ExploreRoute};
use crate::http::HttpRequest;
use crate::session::HopSession;
use crate::ExploreRuntime;

pub use decode::{is_catalogued, reads_like_page, safe_url};

pub const MAX_HOPS: usize = 8;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ResolutionHop {
    pub from_url: String,
    pub to_url: String,
    pub strategy: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub error: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BypassVipConfig {
    pub base_url: String,
    pub api_key: String,
    pub enabled: bool,
    pub timeout_secs: u64,
}

impl Default for BypassVipConfig {
    fn default() -> Self {
        Self {
            base_url: "https://api.bypass.vip/bypass".to_string(),
            api_key: String::new(),
            enabled: false,
            timeout_secs: 15,
        }
    }
}

fn bypass_vip_state() -> &'static Mutex<BypassVipConfig> {
    static CFG: OnceLock<Mutex<BypassVipConfig>> = OnceLock::new();
    CFG.get_or_init(|| Mutex::new(BypassVipConfig::default()))
}

pub fn shortlink_catalog() -> Value {
    let cat = decode::catalog();
    let count = cat.raw.get("entries").and_then(Value::as_array).map_or(0, Vec::len);
    json!({
        "version": cat.raw.get("version").and_then(Value::as_i64).unwrap_or(1),
        "count": count,
        "entries": cat.raw.get("entries").cloned().unwrap_or_else(|| json!([])),
    })
}

pub fn shortlink_list_supported_hosts() -> Value {
    let cat = decode::catalog();
    let count = cat.raw.get("entries").and_then(Value::as_array).map_or(0, Vec::len);
    json!({
        "catalog_hosts_count": count,
        "tier0_strategies": ["base64", "reversed_base64", "hex", "rot13", "url_in_path", "known_query_params"],
        "tier1_specialized_rules": ["adshrink", "network_loop", "ouo", "rekonise", "bstlar", "spaste"],
        "tier2_cloud_fallback": "bypass.vip",
        "tier3_antibot": "flaresolverr",
    })
}

pub fn shortlink_bypass_vip_config(params: &Value) -> Value {
    let mut cfg = bypass_vip_state().lock().unwrap_or_else(|e| e.into_inner());
    if let Some(u) = params.get("base_url").and_then(Value::as_str) {
        if !u.trim().is_empty() {
            cfg.base_url = u.trim().to_string();
        }
    }
    if let Some(k) = params.get("api_key").and_then(Value::as_str) {
        cfg.api_key = k.to_string();
    }
    if let Some(e) = params.get("enabled").and_then(Value::as_bool) {
        cfg.enabled = e;
    }
    if let Some(t) = params.get("timeout").and_then(Value::as_u64) {
        cfg.timeout_secs = t.clamp(3, 60);
    }
    json!({
        "configured": true,
        "base_url": cfg.base_url,
        "enabled": cfg.enabled,
    })
}

#[derive(Debug, Clone)]
pub struct ShortlinkParams {
    pub url: String,
    pub task_id: Option<String>,
    pub method: String,
    pub form_data: Option<BTreeMap<String, String>>,
    pub source_url: String,
    pub explore: bool,
    pub button_hint: Option<Value>,
}

impl ShortlinkParams {
    pub fn from_value(params: &Value) -> Result<Self, String> {
        let url = params
            .get("url")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .ok_or_else(|| "Missing 'url' parameter".to_string())?
            .to_string();
        let form_data = params.get("form_data").and_then(Value::as_object).map(|m| {
            m.iter()
                .map(|(k, v)| (k.clone(), v.as_str().map(str::to_string).unwrap_or_else(|| v.to_string())))
                .collect()
        });
        Ok(Self {
            url,
            task_id: params.get("task_id").and_then(Value::as_str).map(str::to_string),
            method: params.get("method").and_then(Value::as_str).unwrap_or("GET").to_ascii_uppercase(),
            form_data,
            source_url: params.get("source_url").and_then(Value::as_str).unwrap_or("").to_string(),
            explore: params.get("explore").and_then(Value::as_bool).unwrap_or(false),
            button_hint: params.get("button_hint").filter(|v| v.is_object()).cloned(),
        })
    }
}

pub async fn resolve_rpc(runtime: &ExploreRuntime, params: ShortlinkParams) -> ExploreOutcome {
    let route = runtime.deps.resolve_route();
    let proxy_url = match &route {
        ExploreRoute::FallbackToPython { reason } => {
            return ExploreOutcome::fallback(format!("shortlink_route:{reason}"));
        }
        ExploreRoute::Blocked { reason } => {
            return ExploreOutcome::Handled(json!({
                "final_url": params.url,
                "hops": [],
                "error": format!("route blocked: {reason}"),
            }));
        }
        ExploreRoute::Direct => None,
        ExploreRoute::Proxy { proxy_url, .. } => Some(proxy_url.clone()),
    };

    let mut visit = if params.explore { Some(HopSession::default()) } else { None };
    let (final_url, hops) = resolve_chain(
        runtime,
        &params.url,
        proxy_url.as_deref(),
        &params.method,
        params.form_data.as_ref(),
        &params.source_url,
        visit.as_mut(),
    )
    .await;

    if let Some(v) = visit {
        runtime.session.keep_visit(&params.url, &final_url, v);
    }

    let hops_val = serde_json::to_value(&hops).unwrap_or_else(|_| json!([]));
    if !hops.is_empty() {
        runtime.deps.record_shortlink_chain(
            params.task_id.as_deref(),
            &params.url,
            &final_url,
            &hops_val,
        );
    }

    // POST-form Explore handoff to Clearcote button_follower when form returned JS/403 interstitial.
    if params.explore
        && params.method == "POST"
        && !params.source_url.is_empty()
        && hops.last().is_some_and(|h| {
            h.strategy == "form_post_error"
                && h.error.as_deref().is_some_and(|e| {
                    let el = e.to_ascii_lowercase();
                    el.contains("did not return a host link") || el.contains("returned http 403")
                })
        })
    {
        let follow_opts = FollowOptions {
            url: params.source_url.clone(),
            source_url: params.source_url.clone(),
            timeout_secs: 60.0,
            button_hint: params.button_hint.clone(),
            disable_adblock: false,
            auth: None,
        };
        if let ExploreOutcome::Handled(followed) = follower::follow_download(runtime, follow_opts).await {
            if followed.get("direct_url").and_then(Value::as_str).is_some_and(|s| !s.is_empty())
                || followed.get("final_url").and_then(Value::as_str).is_some_and(|s| !s.is_empty())
            {
                return ExploreOutcome::Handled(followed);
            }
        }
    }

    let mut out = json!({
        "final_url": final_url,
        "hops": hops_val,
    });
    if params.explore && hops.last().is_some_and(|h| h.strategy == "captcha_failed") {
        out["captcha"] = json!(true);
    }
    if let Some(err) = hops.last().and_then(|h| h.error.as_deref()) {
        out["error"] = json!(err);
    }
    ExploreOutcome::Handled(out)
}

pub async fn resolve_chain(
    runtime: &ExploreRuntime,
    start_url: &str,
    proxy_url: Option<&str>,
    initial_method: &str,
    initial_form: Option<&BTreeMap<String, String>>,
    source_url: &str,
    mut visit: Option<&mut HopSession>,
) -> (String, Vec<ResolutionHop>) {
    let mut current = start_url.trim().to_string();
    let mut hops: Vec<ResolutionHop> = Vec::new();
    let mut visited: HashSet<String> = HashSet::new();
    let mut pending_post = initial_method == "POST";

    for _ in 0..MAX_HOPS {
        if !visited.insert(current.clone()) {
            hops.push(ResolutionHop {
                from_url: current.clone(),
                to_url: current.clone(),
                strategy: "loop_detected".to_string(),
                error: Some("redirect loop detected".to_string()),
            });
            break;
        }

        // Handle POST form submission on hop 0.
        if pending_post {
            pending_post = false;
            match submit_post_hop(runtime, &current, proxy_url, initial_form, source_url, visit.as_deref_mut()).await {
                Ok(Some(next)) => {
                    hops.push(ResolutionHop {
                        from_url: current.clone(),
                        to_url: next.clone(),
                        strategy: "form_post".to_string(),
                        error: None,
                    });
                    current = next;
                    continue;
                }
                Ok(None) => {
                    hops.push(ResolutionHop {
                        from_url: current.clone(),
                        to_url: current.clone(),
                        strategy: "form_post_error".to_string(),
                        error: Some("POST form did not return a host link".to_string()),
                    });
                    break;
                }
                Err(err) => {
                    hops.push(ResolutionHop {
                        from_url: current.clone(),
                        to_url: current.clone(),
                        strategy: "form_post_error".to_string(),
                        error: Some(err),
                    });
                    break;
                }
            }
        }

        // Tier 0: Offline deep param / encoding decode.
        if let Some(next) = decode::deep_param_decode(&current) {
            hops.push(ResolutionHop {
                from_url: current.clone(),
                to_url: next.clone(),
                strategy: "tier0_deep_param".to_string(),
                error: None,
            });
            current = next;
            continue;
        }

        // Tier 1: Specialized offline URL rewrite.
        if let Some(next) = decode::specialized_rewrite(&current) {
            hops.push(ResolutionHop {
                from_url: current.clone(),
                to_url: next.clone(),
                strategy: "tier1_specialized".to_string(),
                error: None,
            });
            current = next;
            continue;
        }

        // Stop if we reached a dedicated file host or a non-shortlink non-redirect destination.
        if !hops.is_empty() && runtime.deps.match_dedicated_plugin(&current).is_some() {
            break;
        }

        // Tier 1b: Single-hop HTTP fetch (no auto-follow so we record every hop + enforce SSRF).
        let mut req = HttpRequest::get(&current);
        req.follow_redirects = false;
        req.proxy_url = proxy_url.map(str::to_string);
        req.timeout_ms = 10_000;
        req.max_bytes = 512 * 1024;
        if !source_url.is_empty() && hops.is_empty() {
            req.headers.insert("Referer".to_string(), source_url.to_string());
        }
        if let Some(v) = visit.as_deref() {
            let cookies = v.cookies_for(&current);
            if !cookies.is_empty() {
                let header = cookies.iter().map(|(k, v)| format!("{k}={v}")).collect::<Vec<_>>().join("; ");
                req.headers.insert("Cookie".to_string(), header);
            }
        }

        let resp = match runtime.http.send(req).await {
            Ok(r) => r,
            Err(err) => {
                hops.push(ResolutionHop {
                    from_url: current.clone(),
                    to_url: current.clone(),
                    strategy: "http_error".to_string(),
                    error: Some(err),
                });
                break;
            }
        };
        if let Some(v) = visit.as_deref_mut() {
            v.store_set_cookies(&current, &resp.set_cookies);
        }

        if (300..400).contains(&resp.status) {
            let loc = resp.header("location");
            if !loc.is_empty() {
                let joined = Url::parse(&current).ok().and_then(|b| b.join(loc).ok()).map(|u| u.to_string()).unwrap_or_else(|| loc.to_string());
                if let Some(safe) = safe_url(&joined, &current) {
                    hops.push(ResolutionHop {
                        from_url: current.clone(),
                        to_url: safe.clone(),
                        strategy: format!("http_{}", resp.status),
                        error: None,
                    });
                    current = safe;
                    continue;
                }
                hops.push(ResolutionHop {
                    from_url: current.clone(),
                    to_url: current.clone(),
                    strategy: "ssrf_blocked".to_string(),
                    error: Some(format!("blocked unsafe redirect target: {loc}")),
                });
                break;
            }
        }

        let ctype = resp.header("content-type").to_ascii_lowercase();
        let is_html = ctype.contains("html") || ctype.is_empty();
        if resp.status == 200 && is_html && (is_catalogued(&current) || !hops.is_empty()) {
            let body = resp.text_lossy();
            if let Some(bmf) = decode::decode_bluemediafiles(&body, &current) {
                hops.push(ResolutionHop {
                    from_url: current.clone(),
                    to_url: bmf.clone(),
                    strategy: "tier1_bluemediafiles".to_string(),
                    error: None,
                });
                current = bmf;
                continue;
            }
            let targets = decode::extract_static_targets(&current, &body, 8);
            if let Some(next) = targets.into_iter().find(|t| !visited.contains(t)) {
                hops.push(ResolutionHop {
                    from_url: current.clone(),
                    to_url: next.clone(),
                    strategy: "static_html".to_string(),
                    error: None,
                });
                current = next;
                continue;
            }
        }

        // Optional Tier 2: bypass.vip cloud fallback if explicitly configured & enabled.
        let bv = bypass_vip_state().lock().unwrap_or_else(|e| e.into_inner()).clone();
        if bv.enabled && is_catalogued(&current) {
            if let Some(next) = query_bypass_vip(runtime, &current, &bv, proxy_url).await {
                hops.push(ResolutionHop {
                    from_url: current.clone(),
                    to_url: next.clone(),
                    strategy: "tier2_bypass_vip".to_string(),
                    error: None,
                });
                current = next;
                continue;
            }
        }
        break;
    }

    (current, hops)
}

async fn submit_post_hop(
    runtime: &ExploreRuntime,
    url: &str,
    proxy_url: Option<&str>,
    form_data: Option<&BTreeMap<String, String>>,
    source_url: &str,
    mut visit: Option<&mut HopSession>,
) -> Result<Option<String>, String> {
    let mut req = HttpRequest::get(url);
    req.method = "POST".to_string();
    req.follow_redirects = false;
    req.proxy_url = proxy_url.map(str::to_string);
    req.form_body = Some(form_data.cloned().unwrap_or_default());
    req.timeout_ms = 12_000;
    if !source_url.is_empty() {
        req.headers.insert("Referer".to_string(), source_url.to_string());
    }
    let resp = runtime.http.send(req).await?;
    if let Some(v) = visit.as_deref_mut() {
        v.store_set_cookies(url, &resp.set_cookies);
    }
    if resp.status == 403 {
        return Err("POST form returned HTTP 403".to_string());
    }
    if (300..400).contains(&resp.status) {
        let loc = resp.header("location");
        if !loc.is_empty() {
            let joined = Url::parse(url).ok().and_then(|b| b.join(loc).ok()).map(|u| u.to_string()).unwrap_or_else(|| loc.to_string());
            return Ok(safe_url(&joined, url));
        }
    }
    if resp.status == 200 {
        let body = resp.text_lossy();
        let targets = decode::extract_static_targets(url, &body, 8);
        if let Some(next) = targets.into_iter().next() {
            return Ok(Some(next));
        }
    }
    Ok(None)
}

async fn query_bypass_vip(
    runtime: &ExploreRuntime,
    url: &str,
    cfg: &BypassVipConfig,
    proxy_url: Option<&str>,
) -> Option<String> {
    let mut req = HttpRequest::get(&cfg.base_url);
    req.method = "POST".to_string();
    req.proxy_url = proxy_url.map(str::to_string);
    req.timeout_ms = cfg.timeout_secs * 1000;
    let mut form = BTreeMap::new();
    form.insert("url".to_string(), url.to_string());
    req.form_body = Some(form);
    if !cfg.api_key.is_empty() {
        req.headers.insert("x-api-key".to_string(), cfg.api_key.clone());
    }
    let resp = runtime.http.send(req).await.ok()?;
    if resp.status != 200 {
        return None;
    }
    let data: Value = serde_json::from_slice(&resp.body).ok()?;
    let result = data.get("result").and_then(Value::as_str)?;
    safe_url(result, url)
}

//! What the engine says about routes, read into the shapes the Connections page draws.

use std::collections::HashMap;
use std::time::{SystemTime, UNIX_EPOCH};

use gpui_kit::Rgba;
use serde_json::Value;

use crate::i18n::{fill, t};
use crate::live::EngineApi;
use crate::routes_providers::{provider, Provider, PROVIDERS};
use crate::theme::UiPalette;

pub const UNKNOWN: &str = "—";

/// One route profile. `raw` is the whole object, sent back unchanged when a field is edited.
#[derive(Clone)]
pub struct Route {
    pub id: String,
    pub kind: String,
    pub endpoint: Option<String>,
    pub region: Option<String>,
    pub enabled: bool,
    pub raw: Value,
}

fn text(value: &Value, key: &str) -> Option<String> {
    value[key].as_str().filter(|s| !s.is_empty()).map(str::to_string)
}

impl Route {
    pub fn from_value(value: &Value) -> Option<Self> {
        Some(Self {
            id: text(value, "id")?,
            kind: text(value, "kind")?,
            endpoint: text(value, "endpoint"),
            region: text(value, "region"),
            enabled: value["enabled"].as_bool().unwrap_or(true),
            raw: value.clone(),
        })
    }

    pub fn is_direct(&self) -> bool {
        self.kind == "direct"
    }

    pub fn is_proxy(&self) -> bool {
        matches!(self.kind.as_str(), "http_proxy" | "socks5" | "docker_socks5")
    }

    /// The name inside its provider's table, for example "Stockholm".
    pub fn name(&self) -> String {
        match &self.region {
            Some(region) => region.clone(),
            None if self.is_direct() => t("routesExt.direct").into(),
            None if self.is_proxy() => self.address(),
            None => self.id.clone(),
        }
    }

    /// Host and port without the scheme.
    pub fn address(&self) -> String {
        let endpoint = self.endpoint.as_deref().unwrap_or(&self.id);
        endpoint.split_once("://").map_or(endpoint, |(_, rest)| rest).to_string()
    }

    /// Which row of the provider list it belongs to; `None` for proxies, which have their own tab.
    pub fn provider_id(&self) -> Option<&str> {
        if self.is_direct() {
            return Some("direct");
        }
        if self.id.starts_with("tor-") {
            return Some("tor");
        }
        if !matches!(self.kind.as_str(), "wireguard" | "system_vpn") {
            return None;
        }
        let mut parts = self.id.splitn(3, '-');
        let known = match (parts.next(), parts.next(), parts.next()) {
            (Some("wg" | "sys"), Some(id), Some(_)) => provider(id),
            _ => None,
        };
        Some(known.map_or("custom", |p| p.id))
    }

    /// t("routesExt.direct"), "Mullvad VPN · Stockholm" or a proxy address.
    pub fn label(&self) -> String {
        if self.is_direct() {
            return t("routesExt.direct").into();
        }
        if self.is_proxy() {
            return self.address();
        }
        match self.provider_id().and_then(provider) {
            Some(p) => format!("{} · {}", p.name.split(" (").next().unwrap_or(p.name), self.name()),
            None => self.name(),
        }
    }

    /// Whether its keys are in MossDL, so its tunnel runs here and not in another app.
    pub fn runs_in_mossdl(&self) -> bool {
        self.raw["credential_ref"].is_string() && self.raw["tunnel"] != "system"
    }
}

/// The result of the last check, exactly as the engine reported it.
#[derive(Clone, Default, Debug)]
pub struct Health {
    pub checking: bool,
    pub healthy: bool,
    /// Seconds since 1970.
    pub checked_at: f64,
    pub ip: Option<String>,
    pub error: Option<String>,
    pub latency_ms: Option<f64>,
    pub tunnel: Option<Value>,
}

pub fn now() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0.0, |d| d.as_secs_f64())
}

impl Health {
    /// From the `health` object of route_health, vpn_connect and route_next_healthy.
    pub fn from_engine(value: &Value) -> Self {
        Self {
            checking: false,
            healthy: value["healthy"].as_bool().unwrap_or(false),
            checked_at: value["checked_at"].as_f64().unwrap_or_else(now),
            ip: text(value, "public_ip"),
            error: text(value, "error"),
            latency_ms: value["latency_ms"].as_f64(),
            tunnel: None,
        }
    }

    pub fn failed(error: String) -> Self {
        Self { checked_at: now(), error: Some(error), ..Default::default() }
    }

    pub fn dot(health: Option<&Self>, p: UiPalette) -> Rgba {
        match health {
            Some(h) if h.checking => p.fg_accent,
            Some(h) if h.healthy => p.success,
            Some(h) if h.checked_at > 0.0 => p.danger,
            _ => p.fg_faint,
        }
    }

    pub fn status(health: Option<&Self>, direct: bool) -> &'static str {
        match health {
            Some(h) if h.checking => t("routesExt.checking"),
            Some(h) if h.healthy && direct => t("routesExt.online"),
            Some(h) if h.healthy => t("routesExt.tunnelUp"),
            Some(h) if h.checked_at > 0.0 => t("routesExt.down"),
            _ => t("routesExt.notChecked"),
        }
    }

    pub fn ip_text(health: Option<&Self>) -> String {
        health.and_then(|h| h.ip.clone()).unwrap_or_else(|| UNKNOWN.into())
    }

    pub fn latency_text(health: Option<&Self>) -> String {
        match health {
            Some(h) if h.checking => "…".into(),
            Some(Self { latency_ms: Some(ms), .. }) => format!("{ms:.0} ms"),
            _ => UNKNOWN.into(),
        }
    }

    pub fn latency_ink(health: Option<&Self>, p: UiPalette) -> Rgba {
        match health.and_then(|h| h.latency_ms) {
            Some(ms) if ms < 80.0 => p.success,
            Some(ms) if ms < 200.0 => p.warning,
            Some(_) => p.danger,
            None => p.fg_strong,
        }
    }

    pub fn ago(health: Option<&Self>, never: &str) -> String {
        let at = health.map_or(0.0, |h| h.checked_at);
        if at <= 0.0 {
            return never.into();
        }
        match (now() - at).max(0.0).round() as u64 {
            s if s < 60 => t("routesExt.justNow").into(),
            s if s < 3600 => fill("routesExt.minAgo", &[("count", &((s + 30) / 60).to_string())]),
            s => fill("routesExt.hoursAgo", &[("count", &((s + 1800) / 3600).to_string())]),
        }
    }
}

/// Ask the engine to check one route. Blocking; runs off the UI thread.
pub fn check_route(engine: &dyn EngineApi, route: &Route) -> Result<Health, String> {
    use serde_json::json;
    if route.is_proxy() {
        let kind = if route.kind == "http_proxy" { "http_proxy" } else { "socks5" };
        let mut params = json!({ "endpoint": route.endpoint.clone().unwrap_or_default(), "kind": kind });
        if let Some(login) = text(&route.raw, "credential_ref") {
            params["credential_ref"] = login.into();
        }
        let answer = engine.request("routes_test_proxy_download", params)?;
        let healthy = answer["ok"].as_bool().unwrap_or(false);
        return Ok(Health {
            healthy,
            checked_at: now(),
            ip: text(&answer, "egress_ip"),
            latency_ms: answer["latency_ms"].as_f64().filter(|_| healthy),
            error: if healthy { None } else { text(&answer, "error") },
            ..Default::default()
        });
    }
    let mut health = Health::from_engine(&engine.request("route_health", json!({ "profile_id": route.id }))?);
    if route.kind == "wireguard" && route.raw["tunnel"] != "system" {
        let tunnels = engine.request("tunnel_status", json!({}))?;
        health.tunnel = tunnels.get(&route.id).filter(|t| t.is_object()).cloned();
    }
    Ok(health)
}

/// One row of the provider list.
pub struct Entry {
    pub id: &'static str,
    pub name: &'static str,
    pub sub: String,
    pub provider: Option<&'static Provider>,
    pub routes: Vec<Route>,
}

/// `one` and `many` are text keys, each holding {{count}}.
pub fn count_text(count: usize, one: &'static str, many: &'static str) -> String {
    fill(if count == 1 { one } else { many }, &[("count", &count.to_string())])
}

/// "Your connections" and "All providers", filtered by the search text.
pub fn entries(routes: &[Route], query: &str) -> (Vec<Entry>, Vec<Entry>) {
    let mut by_provider: HashMap<&str, Vec<Route>> = HashMap::new();
    for route in routes {
        if let Some(id) = route.provider_id() {
            by_provider.entry(id).or_default().push(route.clone());
        }
    }
    let direct = by_provider.remove("direct").unwrap_or_default();
    let sub = t("routesExt.directSubtitle").to_string();
    let mut mine = vec![Entry { id: "direct", name: t("routesExt.direct"), sub, provider: None, routes: direct }];
    let mut rest = Vec::new();
    for p in PROVIDERS {
        let routes = by_provider.remove(p.id).unwrap_or_default();
        let sub = if routes.is_empty() { p.badge_text().to_string().into() } else { count_text(routes.len(), "routesExt.locationCountOne", "routesExt.locationCountOther") };
        let list = if routes.is_empty() { &mut rest } else { &mut mine };
        list.push(Entry { id: p.id, name: p.name, sub, provider: Some(p), routes });
    }
    if let Some(routes) = by_provider.remove("custom") {
        mine.push(Entry { sub: fill("routesExt.countImported", &[("count", &routes.len().to_string())]), routes, ..custom_entry() });
    }
    let query = query.trim().to_lowercase();
    let matches = |e: &Entry| query.is_empty() || e.name.to_lowercase().contains(&query);
    mine.retain(matches);
    rest.retain(matches);
    (mine, rest)
}

/// WireGuard locations of a provider MossDL has no guide for.
pub fn custom_entry() -> Entry {
    Entry { id: "custom", name: t("routesExt.otherWireGuard"), sub: t("routesExt.anyProvider").into(), provider: None, routes: Vec::new() }
}

/// "Stockholm, SE" becomes "stockholm-se".
pub fn slug(name: &str, fallback: &str) -> String {
    let dashed: String = name.to_lowercase().chars().map(|c| if c.is_ascii_alphanumeric() { c } else { '-' }).collect();
    let words: Vec<&str> = dashed.split('-').filter(|word| !word.is_empty()).collect();
    if words.is_empty() { fallback.into() } else { words.join("-") }
}

/// A location name from a file such as "mullvad-se-sto-wg-001.conf".
pub fn location_from_file(path: &std::path::Path) -> String {
    let stem = path.file_stem().map(|s| s.to_string_lossy().replace('_', " ")).unwrap_or_default();
    stem.trim().to_string()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn route(id: &str, kind: &str) -> Route {
        Route::from_value(&json!({ "id": id, "kind": kind, "region": "Oslo" })).unwrap()
    }

    #[test]
    fn routes_belong_to_the_right_provider() {
        for (id, kind, owner) in [
            ("direct", "direct", Some("direct")),
            ("wg-mullvad-oslo", "wireguard", Some("mullvad")),
            ("sys-tailscale-exit", "system_vpn", Some("tailscale")),
            ("tor-local-9050", "socks5", Some("tor")),
            ("wg-home", "wireguard", Some("custom")),
            ("sys-system-office", "system_vpn", Some("custom")),
            ("px-http-a-80", "http_proxy", None),
        ] {
            assert_eq!(route(id, kind).provider_id(), owner, "{id}");
        }
        assert_eq!(route("wg-nordvpn-oslo", "wireguard").label(), "NordVPN · Oslo");
    }

    #[test]
    fn names_become_ids() {
        assert_eq!(slug(" São Paulo, BR ", "location"), "s-o-paulo-br");
        assert_eq!(slug("東京", "location"), "location");
        assert_eq!(location_from_file(std::path::Path::new("C:/x/SE_12.conf")), "SE 12");
    }

    #[test]
    fn an_unchecked_route_claims_nothing() {
        assert_eq!(Health::status(None, true), "Not checked");
        assert_eq!(Health::ip_text(None), UNKNOWN);
        assert_eq!(Health::latency_text(None), UNKNOWN);
        assert_eq!(Health::status(Some(&Health::from_engine(&json!({}))), true), "Down");
    }
}

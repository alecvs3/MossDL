//! Fail-closed route resolution for pure-Rust direct probes and transfers.
//!
//! A proxy is never replaced by a direct socket. A VPN app that is off is, when `routes.allowDirectFallback` is on.
use super::vpn_watch::{may_go_direct, off_reason};
use crate::control_plane::keychain::Keychain;
use crate::control_plane::route_rpc::with_sign_in;
use crate::control_plane::store::RustTaskStore;
use crate::control_plane::tunnels::{runs_here, NoTunnel, Tunnels};
use crate::control_plane::vpn::program::Programs;
use crate::control_plane::vpn::{adapters, expressvpn, tailscale};
use serde_json::Value;
use std::sync::Arc;
use url::Url;

#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) struct ResolvedRoute {
    pub profile_id: String,
    pub kind: String,
    pub proxy_url: Option<String>,
    pub verify_not_ip: Option<String>,
    pub healthcheck_url: Option<String>,
    /// How the VPN is called in messages.
    pub vpn_name: String,
    /// Why this download uses the normal connection although a VPN is chosen.
    pub vpn_off: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub(crate) enum RouteCheck {
    Ready(ResolvedRoute),
    Fallback(&'static str),
    Blocked(String),
    /// The VPN is off and may not be replaced by the normal connection.
    Held { reason: String, detail: String },
}

/// How this computer's VPN is asked. Tests put their own in place.
#[derive(Clone)]
pub(crate) struct VpnProbe {
    /// Whether an adapter of the route's VPN app is connected.
    pub up: Arc<dyn Fn(&str) -> bool + Send + Sync>,
    /// The address to avoid seeing in a leak check, or why the VPN is off.
    pub ready: Arc<dyn Fn(&str) -> Result<Option<String>, String> + Send + Sync>,
    /// Runs the WireGuard routes.
    pub tunnels: Option<Arc<Tunnels>>,
    /// Holds the sign-ins of proxies.
    pub secrets: Option<Arc<Keychain>>,
}

impl Default for VpnProbe {
    fn default() -> Self {
        Self { up: Arc::new(system_vpn_up), ready: Arc::new(system_vpn_ready), tunnels: None, secrets: None }
    }
}

const GENERIC_TOKENS: &[&str] = &[
    "vpn", "tunnel", "tap", "tun", "wireguard", "wintun", "wg", "adapter", "network",
    "connection", "client", "profile", "route", "sec", "safe", "fast", "default",
    "custom", "sys", "system",
];

pub(super) fn resolve_route(
    store: &RustTaskStore,
    settings: &Value,
    requested_profile_id: Option<&str>,
    vpn: &VpnProbe,
) -> Result<RouteCheck, String> {
    if settings["network"]["speedLimit"] == true {
        return Ok(RouteCheck::Fallback("route_or_bandwidth_policy"));
    }
    resolve_route_unthrottled(store, settings, requested_profile_id, vpn)
}

/// `resolve_route` for a caller that applies the speed limit itself (the orchestrator).
pub(crate) fn resolve_route_unthrottled(
    store: &RustTaskStore,
    settings: &Value,
    requested_profile_id: Option<&str>,
    vpn: &VpnProbe,
) -> Result<RouteCheck, String> {
    let active_setting = settings["routes"]["activeLocation"]
        .as_str()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .unwrap_or("direct");
    let profile_id = requested_profile_id
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .unwrap_or(active_setting);

    let Some(profile) = store.get_route_profile(profile_id)? else {
        return Ok(RouteCheck::Fallback("route_or_bandwidth_policy"));
    };
    if settings["network"]["proxy"] == true {
        let ok_settings_proxy = profile_id == "settings-proxy"
            && profile["kind"].as_str() == Some("http_proxy")
            && profile["enabled"].as_bool().unwrap_or(true);
        if !ok_settings_proxy {
            return Ok(RouteCheck::Fallback("route_or_bandwidth_policy"));
        }
    }
    let kind = profile["kind"].as_str().unwrap_or("direct").to_string();
    let enabled = profile["enabled"].as_bool().unwrap_or(true);
    let healthcheck_url = profile["healthcheck_url"]
        .as_str()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_owned);

    if kind == "direct" {
        return Ok(RouteCheck::Ready(ResolvedRoute {
            profile_id: "direct".into(),
            kind,
            proxy_url: None,
            verify_not_ip: None,
            healthcheck_url,
            vpn_name: String::new(),
            vpn_off: None,
        }));
    }
    if !enabled {
        return Ok(RouteCheck::Blocked(format!("Route profile '{profile_id}' is disabled.")));
    }
    if matches!(kind.as_str(), "http_proxy" | "socks5" | "docker_socks5") {
        let endpoint = profile["endpoint"].as_str().map(str::trim).unwrap_or_default();
        if let Err(err) = validate_proxy_endpoint(&kind, endpoint) {
            return Ok(RouteCheck::Blocked(err));
        }
        let proxy = match profile["credential_ref"].as_str().filter(|s| !s.trim().is_empty()) {
            None => endpoint.to_owned(),
            Some(reference) => {
                let Some(secrets) = vpn.secrets.as_ref().filter(|s| s.available()) else {
                    return Ok(RouteCheck::Fallback("keychain_needs_python"));
                };
                match secrets.resolve(reference) {
                    Ok(Some(secret)) => with_sign_in(endpoint, Some(&secret)),
                    Ok(None) => return Ok(RouteCheck::Blocked(format!("The sign-in of the proxy '{profile_id}' is missing from the keychain."))),
                    Err(why) => return Ok(RouteCheck::Blocked(why)),
                }
            }
        };
        return Ok(RouteCheck::Ready(ResolvedRoute {
            profile_id: profile_id.to_owned(),
            kind,
            proxy_url: Some(proxy),
            verify_not_ip: None,
            healthcheck_url,
            vpn_name: String::new(),
            vpn_off: None,
        }));
    }
    if kind == "system_vpn" {
        let vpn_name = vpn_name(profile_id, profile["region"].as_str());
        let (verify_not_ip, vpn_off) = match (vpn.ready)(profile_id) {
            Ok(home_ip) => (home_ip, None),
            Err(detail) if may_go_direct(settings) => (None, Some(detail)),
            Err(detail) => return Ok(RouteCheck::Held { reason: off_reason(&vpn_name), detail }),
        };
        return Ok(RouteCheck::Ready(ResolvedRoute {
            profile_id: profile_id.to_owned(),
            kind,
            proxy_url: None,
            verify_not_ip,
            healthcheck_url,
            vpn_name,
            vpn_off,
        }));
    }
    if kind == "wireguard" {
        // Without its keys the route belongs to the WireGuard app.
        let Some(tunnels) = vpn.tunnels.as_ref().filter(|_| runs_here(&profile)) else {
            return Ok(RouteCheck::Fallback("wireguard_requires_python"));
        };
        let vpn_name = vpn_name(profile_id, profile["region"].as_str());
        return Ok(match tunnels.ensure(&profile, None) {
            Ok(socks) => RouteCheck::Ready(ResolvedRoute {
                profile_id: profile_id.to_owned(),
                kind,
                // The tunnel's own resolver finds the names, so none is asked for outside it.
                proxy_url: Some(format!("socks5h://{socks}")),
                verify_not_ip: None,
                healthcheck_url,
                vpn_name,
                vpn_off: None,
            }),
            Err(NoTunnel::Engine(reason)) => RouteCheck::Fallback(reason),
            Err(NoTunnel::Failed(detail)) => RouteCheck::Held { reason: tunnel_reason(&vpn_name), detail },
        });
    }
    Ok(RouteCheck::Fallback("unsupported_route_kind"))
}

pub(super) fn validate_proxy_endpoint(kind: &str, endpoint: &str) -> Result<(), String> {
    let parsed = Url::parse(endpoint).map_err(|_| format!("Invalid {kind} endpoint URL."))?;
    let expected = if kind == "http_proxy" { &["http", "https"][..] } else { &["socks5", "socks5h"][..] };
    if !expected.contains(&parsed.scheme()) {
        return Err(format!("Unsupported {kind} scheme '{}'.", parsed.scheme()));
    }
    if parsed.host_str().is_none() || parsed.port().is_none() {
        return Err(format!("{kind} endpoint must include host and port."));
    }
    if !parsed.username().is_empty() || parsed.password().is_some() {
        return Err(format!("{kind} endpoint must store credentials in keychain, not URL."));
    }
    Ok(())
}

fn tunnel_reason(name: &str) -> String {
    format!("The VPN tunnel {name} did not connect. Check the route, then press Resume")
}

/// "ExpressVPN" for the region "ExpressVPN · USA - Seattle", else the route's id.
fn vpn_name(profile_id: &str, region: Option<&str>) -> String {
    region
        .and_then(|region| region.split('·').next())
        .map(str::trim)
        .filter(|name| !name.is_empty())
        .unwrap_or(profile_id)
        .to_owned()
}

/// Any location counts: the traffic is inside the VPN either way. The answer is the address to avoid seeing.
fn system_vpn_ready(profile_id: &str) -> Result<Option<String>, String> {
    if !system_vpn_up(profile_id) {
        return Err("no connected VPN adapter belongs to this route".into());
    }
    let (id, programs) = (profile_id.to_ascii_lowercase(), Programs::system());
    if id.contains("tailscale") {
        return tailscale::exit_problem(&programs).map_or(Ok(None), Err);
    }
    if !id.contains("expressvpn") {
        return Ok(None);
    }
    expressvpn_on(&expressvpn::status(&programs, false, true))
}

fn expressvpn_on(status: &Value) -> Result<Option<String>, String> {
    let text = |key: &str| status[key].as_str().filter(|v| !v.is_empty());
    if status["installed"] != true {
        return Err("ExpressVPN CLI not found".into());
    }
    if status["connected"] == true {
        return Ok(text("pub_ip").map(String::from));
    }
    Err(match text("error") {
        Some(why) => why.to_owned(),
        None if status["logged_in"] == true => "ExpressVPN is disconnected".into(),
        None => "ExpressVPN is signed out".into(),
    })
}

/// Whether the WireGuard app has a tunnel up for this route.
pub(crate) fn wireguard_app_up(profile_id: &str) -> bool {
    let up = adapters::names();
    if specific_tokens(profile_id).is_empty() {
        return up.iter().any(|name| name.contains("wireguard") || name.contains("wintun"));
    }
    adapter_matches_profile(profile_id, &up)
}

/// Whether the VPN app's network adapter for this route is connected right now.
pub(super) fn system_vpn_up(profile_id: &str) -> bool {
    adapter_matches_profile(profile_id, &adapters::names())
}

fn specific_tokens(profile_id: &str) -> Vec<String> {
    profile_id
        .to_ascii_lowercase()
        .split(['-', '_', ' '])
        .filter(|t| t.len() >= 3 && !GENERIC_TOKENS.contains(t))
        .map(str::to_owned)
        .collect()
}

pub(super) fn adapter_matches_profile(profile_id: &str, up_adapters: &[String]) -> bool {
    let specific = specific_tokens(profile_id);
    if !specific.is_empty() {
        return up_adapters.iter().any(|name| specific.iter().any(|t| name.contains(t)));
    }
    if matches!(profile_id, "system_vpn" | "vpn") {
        return !up_adapters.is_empty();
    }
    false
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn expressvpn_counts_at_any_location_but_not_signed_out() {
        let on = |connected: bool, signed_in: bool| expressvpn_on(&serde_json::json!({ "installed": true, "connected": connected, "logged_in": signed_in, "pub_ip": "192.0.2.1" }));
        assert_eq!(on(true, true), Ok(Some("192.0.2.1".into())));
        assert!(on(false, false).unwrap_err().contains("signed out"));
        assert!(on(false, true).unwrap_err().contains("disconnected"));
    }

    #[test]
    fn vpn_names_match_the_python_engine() {
        assert_eq!(vpn_name("sys-expressvpn-usa-seattle", Some("ExpressVPN · USA - Seattle")), "ExpressVPN");
        assert_eq!(vpn_name("sys-mullvad", Some("Mullvad")), "Mullvad");
        assert_eq!(vpn_name("sys-mullvad", Some(" · x")), "sys-mullvad");
        assert_eq!(vpn_name("sys-mullvad", None), "sys-mullvad");
    }

    #[test]
    fn proxy_validation_and_adapter_matching() {
        assert!(validate_proxy_endpoint("http_proxy", "http://127.0.0.1:8080").is_ok());
        assert!(validate_proxy_endpoint("socks5", "socks5://127.0.0.1:1080").is_ok());
        assert!(validate_proxy_endpoint("http_proxy", "http://user:pw@127.0.0.1:8080").is_err());
        assert!(validate_proxy_endpoint("http_proxy", "ftp://127.0.0.1:8080").is_err());
        assert!(adapter_matches_profile("sys-expressvpn-usa-anchorage", &["expressvpn wintun driver".into()]));
        assert!(!adapter_matches_profile("sys-expressvpn-usa-anchorage", &["mullvad wintun".into()]));
    }
}

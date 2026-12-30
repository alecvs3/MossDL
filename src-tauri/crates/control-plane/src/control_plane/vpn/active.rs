//! Choosing a route for everything, and leaving it. Only while the Python engine sleeps: a running one keeps the
//! active route in memory. Here nothing is kept; each download and page asks `direct_route.rs` again.

use super::expressvpn;
use crate::control_plane::dev_log::DevLogSink;
use crate::control_plane::direct_transfer::may_go_direct;
use crate::control_plane::route_health::NoCheck;
use crate::control_plane::router::RustControlPlane;
use crate::control_plane::store::RustTaskStore;
use serde_json::{json, Value};
use std::time::Duration;

pub(super) fn active(store: &RustTaskStore) -> Result<String, String> {
    Ok(store.get_setting("active_route_profile")?.and_then(|v| v.as_str().map(String::from)).filter(|id| !id.is_empty()).unwrap_or_else(|| "direct".into()))
}

pub(super) fn log(log: &DevLogSink, level: &str, message: &str, context: Value) {
    log.record(level, "control_plane", "cp:vpn", message, None, None, None, Some(context), None);
}

impl RustControlPlane {
    pub(super) fn vpn_connect(&self, store: &RustTaskStore, id: &str) -> Result<Value, NoCheck> {
        let route = store.get_route_profile(id).map_err(NoCheck::Failed)?.ok_or_else(|| NoCheck::Failed(format!("route profile '{id}' not found")))?;
        let before = active(store).map_err(NoCheck::Failed)?;
        let mut already = id == before;
        let mut express = None;
        if route["kind"] == "system_vpn" && id.starts_with("sys-expressvpn-") {
            let (started, now) = expressvpn::connect_saved(&self.vpn.programs, id).map_err(NoCheck::Failed)?;
            already = started.is_none();
            if started.is_some() {
                self.vpn.set_started(started);
            }
            express = Some(now);
        }
        if before != id {
            store.set_setting("active_route_profile", &json!(id)).map_err(NoCheck::Failed)?;
        }
        let mut health = self.check_route_now(store, id, express.as_ref())?;
        for _ in 0..3 {
            // Names are often not found for a moment after a VPN switches; one miss is not a dead route.
            if already || !health["error"].as_str().unwrap_or_default().contains("internet check failed") {
                break;
            }
            std::thread::sleep(Duration::from_secs(1));
            health = self.check_route_now(store, id, express.as_ref())?;
        }
        let healthy = health["healthy"] == true;
        if healthy {
            self.vpn.used.note(Some(id), health["public_ip"].as_str());
        }
        log(&self.dev_log(), if healthy { "INFO" } else { "WARN" }, "[ROUTE_CONNECT] A route was chosen",
            json!({ "route_id": id, "previous_route_id": before, "already_connected": already, "healthy": healthy, "error": health["error"] }));
        let tunnel = self.tunnels.status().map_err(NoCheck::Failed)?[id].clone();
        Ok(json!({ "active_route_id": id, "previous_route_id": before, "already_connected": already, "connected": healthy, "health": health, "tunnel": tunnel }))
    }

    pub(super) fn vpn_disconnect(&self, store: &RustTaskStore) -> Result<Value, String> {
        let before = active(store)?;
        if let Some(ours) = self.vpn.started().filter(|_| before.starts_with("sys-expressvpn-")) {
            let now = expressvpn::status(&self.vpn.programs, true, false);
            if let Some(why) = now["error"].as_str() {
                return Err(why.into());
            }
            // One that the person connected, or moved elsewhere, is left alone.
            if now["connected"] == true && now["region"] == ours.as_str() && expressvpn::disconnect(&self.vpn.programs)?["connected"] == true {
                return Err("ExpressVPN is still connected.".into());
            }
            self.vpn.set_started(None);
        }
        store.set_setting("active_route_profile", &json!("direct"))?;
        self.tunnels.retain(&Default::default());
        Ok(json!({ "active_route_id": "direct", "connected": false, "previous_route_id": before }))
    }

    /// `route_state` says how pages would go out now.
    pub(super) fn vpn_status(&self, store: &RustTaskStore) -> Result<Value, String> {
        let id = active(store)?;
        let route = store.get_route_profile(&id)?;
        let tunnels = self.tunnels.status()?;
        let kind = route.as_ref().and_then(|r| r["kind"].as_str()).unwrap_or_default();
        let error = match (&route, kind) {
            (None, _) => Some(format!("route profile '{id}' is no longer configured")),
            (Some(_), "system_vpn") if !may_go_direct(&store.get_settings()?) && !(self.direct.vpn_probe().up)(&id) => {
                Some(format!("System VPN '{id}' adapter is disconnected or not installed. Please connect in your VPN app."))
            }
            _ => None,
        };
        let proxied = matches!(kind, "http_proxy" | "socks5" | "docker_socks5") || tunnels[&id].is_object();
        Ok(json!({ "active_route_id": id, "route_state": { "profile_id": id, "proxy": proxied && error.is_none(), "error": error }, "tunnels": tunnels }))
    }
}

/// A settings change that names another route or proxy, made whole: the route's kind and id agree, and a proxy has
/// its own route. Answers the changes to store, after saving what they need.
pub(crate) fn settle_settings(store: &RustTaskStore, patch: &Value) -> Result<Value, String> {
    const KINDS: [(&str, &str); 5] =
        [("Direct", "direct"), ("SOCKS5", "socks5"), ("HTTP Proxy", "http_proxy"), ("System VPN", "system_vpn"), ("WireGuard", "wireguard")];
    let mut patch = patch.clone();
    let now = store.get_settings()?;
    let wanted = |section: &str, key: &str| patch[section].get(key).unwrap_or(&now[section][key]).clone();
    let (proxy, address) = (wanted("network", "proxy") == true, wanted("network", "proxyAddr"));
    let proxy_changed = ["proxy", "proxyAddr"].iter().any(|key| patch["network"].get(key).is_some());
    let endpoint = proxy.then(|| proxy_endpoint(address.as_str().unwrap_or_default())).transpose()?;
    let routes = store.list_route_profiles()?;
    let mut chosen = None;
    if let Some(label) = patch["routes"].get("routeType").cloned() {
        let label = label.as_str().unwrap_or_default();
        let kind = KINDS.iter().find(|(name, kind)| *name == label || *kind == label).map(|(_, kind)| *kind);
        let route = routes.iter().find(|r| kind.is_some_and(|kind| r["kind"] == kind) && r["enabled"] != false);
        chosen = Some(route.ok_or_else(|| format!("no enabled {label} route profile is configured"))?);
    }
    if let Some(id) = patch["routes"].get("activeLocation").filter(|_| chosen.is_none()) {
        chosen = Some(routes.iter().find(|r| r["id"] == *id).ok_or("active route profile is not configured")?);
    }
    if let Some(route) = chosen {
        let kind = KINDS.iter().find(|(_, kind)| route["kind"] == *kind).map_or("Direct", |(name, _)| name);
        patch["routes"]["activeLocation"] = route["id"].clone();
        patch["routes"]["routeType"] = json!(kind);
    }
    if proxy_changed {
        if let Some(endpoint) = endpoint {
            let route = json!({ "id": "settings-proxy", "kind": "http_proxy", "endpoint": endpoint, "enabled": true });
            crate::control_plane::wave4_rpc::handle_route_save(store, &route)?;
            patch["routes"]["activeLocation"] = json!("settings-proxy");
        } else if active(store)? == "settings-proxy" && chosen.is_none() {
            patch["routes"]["activeLocation"] = json!("direct");
        }
    }
    Ok(patch)
}

fn proxy_endpoint(address: &str) -> Result<String, String> {
    let address = address.trim();
    let whole = if address.contains("://") { address.to_owned() } else { format!("http://{address}") };
    let usable = url::Url::parse(&whole).is_ok_and(|url| {
        // `Url` leaves out a port that is the usual one, so the text is asked for it.
        let host = whole.split_once("://").map_or("", |(_, rest)| rest.split(['/', '?', '#']).next().unwrap_or_default());
        let named = host.rsplit_once(':').is_some_and(|(_, port)| port.parse::<u16>().is_ok_and(|port| port > 0));
        matches!(url.scheme(), "http" | "https") && url.host_str().is_some() && named
    });
    if usable { Ok(whole) } else { Err("proxyAddr must be a host:port or http(s)://host:port address".into()) }
}

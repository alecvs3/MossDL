//! Calls about routes: WireGuard files, tunnels, checks and public proxies. While the Python engine runs, what
//! changes a route goes through it, because it keeps the active route in memory; it asks here for the tunnels.

use super::public_proxies;
use super::route_health::NoCheck;
use super::router::{RouteDecision, RustControlPlane};
use super::store::RustTaskStore;
use super::tunnels::NoTunnel;
use super::{wave4_rpc, wireguard_conf};
use crate::archive::ranges::Way;
use serde_json::{json, Value};
use std::collections::HashSet;

pub(super) const CALLS: &[&str] = &[
    "route_import_wireguard", "route_save_wireguard", "route_delete", "delete_route_profile", "tunnel_status", "route_health",
    "routes_fetch_public_proxies", "fetch_public_proxies", "routes_test_proxy_download", "test_proxy_download",
];

impl RustTaskStore {
    /// The active route and those of downloads that are under way.
    pub(super) fn routes_in_use(&self) -> Result<HashSet<String>, String> {
        let active = self.get_setting("active_route_profile")?.and_then(|v| v.as_str().map(String::from));
        let mut routes = self.with_conn(|c| {
            let mut found = c.prepare("SELECT DISTINCT route_profile_id FROM tasks WHERE route_profile_id IS NOT NULL
                AND state NOT IN ('completed','canceled','failed','paused','needs_user','queued','pending_probe')").map_err(|e| e.to_string())?;
            let rows = found.query_map([], |r| r.get::<_, String>(0)).map_err(|e| e.to_string())?;
            rows.collect::<Result<HashSet<_>, _>>().map_err(|e| e.to_string())
        })?;
        routes.extend(active);
        Ok(routes)
    }
}

impl RustControlPlane {
    pub(super) fn try_handle_route(&self, store: &RustTaskStore, method: &str, params: &Value, python_running: bool) -> Result<RouteDecision, String> {
        let forward = |reason| Ok(RouteDecision::ForwardToPython { reason });
        let given = |key: &str| params[key].as_str().ok_or(format!("{key} is required"));
        let answer = match method {
            "route_import_wireguard" => wireguard_conf::parse(given("conf_text")?)?,
            "tunnel_status" => self.tunnels.status()?,
            "route_save_wireguard" | "route_delete" | "delete_route_profile" | "route_health" if python_running => {
                return forward("engine_holds_the_active_route");
            }
            "route_save_wireguard" => {
                if !self.secrets.available() {
                    return forward("keychain_needs_python");
                }
                self.save_wireguard(store, given("id")?, given("conf_text")?, params)?
            }
            "route_delete" | "delete_route_profile" => {
                let id = given("profile_id")?;
                let reference = store.get_route_profile(id)?.and_then(|p| p["credential_ref"].as_str().filter(|r| !r.is_empty()).map(String::from));
                if reference.is_some() && !self.secrets.available() {
                    return forward("keychain_needs_python");
                }
                self.delete_route(store, id, reference)?
            }
            "route_health" => match self.check_route(store, given("profile_id")?) {
                Ok(health) => health,
                Err(NoCheck::Engine(reason)) => return forward(reason),
                Err(NoCheck::Failed(why)) => return Err(why),
            },
            "routes_fetch_public_proxies" | "fetch_public_proxies" => {
                let way = match self.direct.way_for(store, None) {
                    Ok(Err(reason)) => return forward(reason),
                    Ok(Ok(way)) => Ok(way),
                    Err(why) => Err(why),
                };
                self.public_proxies.get(way, params, &self.dev_log())
            }
            _ => {
                let reference = params["credential_ref"].as_str().filter(|r| !r.is_empty());
                if reference.is_some() && !self.secrets.available() {
                    return forward("keychain_needs_python");
                }
                let secret = reference.map(|r| self.secrets.resolve(r)).transpose()?.flatten();
                public_proxies::try_out(given("endpoint")?, params["kind"].as_str().unwrap_or("http_proxy"), secret.as_deref())
            }
        };
        Ok(RouteDecision::Handled(answer))
    }

    /// The whole file, private key included, goes to the keychain; the route keeps a reference to it.
    fn save_wireguard(&self, store: &RustTaskStore, id: &str, conf: &str, params: &Value) -> Result<Value, String> {
        let parsed = wireguard_conf::parse(conf)?;
        let mut route = json!({
            "id": id.trim(), "kind": "wireguard", "endpoint": parsed["endpoint"], "region": params["region"], "enabled": true,
            "tunnel": params["tunnel"].as_str().filter(|t| !t.is_empty()).unwrap_or("core"),
        });
        wave4_rpc::check_route(&route)?; // before the keychain is touched
        let kept = store.get_route_profile(id.trim())?.and_then(|p| p["credential_ref"].as_str().filter(|r| !r.is_empty()).map(String::from));
        let reference = match &kept {
            Some(reference) => {
                self.secrets.set(&super::keychain::name_of(reference)?, conf)?;
                reference.clone()
            }
            None => self.secrets.put(conf, "wireguard_conf", None)?,
        };
        self.tunnels.stop(id.trim()); // new keys or another server: the next use starts afresh
        self.route_checks.forget(id.trim());
        route["credential_ref"] = json!(reference);
        let saved = wave4_rpc::handle_route_save(store, &route);
        if let (Err(_), None) = (&saved, &kept) {
            self.drop_secret(id, &reference);
        }
        saved
    }

    fn delete_route(&self, store: &RustTaskStore, id: &str, reference: Option<String>) -> Result<Value, String> {
        if id == "direct" {
            return Err("cannot delete direct route".into());
        }
        store.with_conn(|c| c.execute("DELETE FROM route_profiles WHERE id=?1", [id]).map(drop).map_err(|e| e.to_string()))?;
        self.tunnels.stop(id);
        self.route_checks.forget(id);
        // The locations of one account share its key: it goes with the last of them.
        if let Some(reference) = reference {
            if !store.list_route_profiles()?.iter().any(|p| p["credential_ref"] == reference.as_str()) {
                self.drop_secret(id, &reference);
            }
        }
        Ok(json!({ "deleted": id }))
    }

    fn drop_secret(&self, route: &str, reference: &str) {
        if let Err(why) = super::keychain::name_of(reference).and_then(|name| self.secrets.delete(&name)) {
            self.dev_log().record("ERROR", "control_plane", "cp:routes", "[ROUTE_KEY_LEFT] The key of a deleted route is still in the keychain",
                None, None, None, Some(json!({ "route_id": route, "reason": why })), None);
        }
    }

    /// What the running Python engine asks of this side. It never starts a tunnel itself.
    pub fn host_call(&self, method: &str, params: &Value) -> Result<Value, String> {
        let id = || params["route_id"].as_str().filter(|id| !id.is_empty()).ok_or("route_id is required");
        self.try_attach_store();
        match method {
            "tunnel_ensure" => {
                let store = self.store()?.ok_or("the download database is not ready")?;
                let route = store.get_route_profile(id()?)?.ok_or("the route is no longer configured")?;
                let config = Some(params["config"].clone()).filter(Value::is_object);
                match self.tunnels.ensure(&route, config) {
                    Ok(socks) => Ok(json!({ "socks": socks })),
                    Err(NoTunnel::Engine(reason)) => Ok(json!({ "config_needed": reason })),
                    Err(NoTunnel::Failed(why)) => Err(why),
                }
            }
            "tunnel_stop" => {
                self.tunnels.stop(id()?);
                Ok(Value::Null)
            }
            "tunnel_retain" => {
                self.tunnels.retain(&params["keep"].as_array().into_iter().flatten().filter_map(|v| v.as_str().map(String::from)).collect());
                Ok(Value::Null)
            }
            "tunnel_status" => self.tunnels.status(),
            // Which ExpressVPN location MossDL connected must outlive the engine, so it is kept here.
            "vpn_started" => {
                if let Some(region) = params.get("region") {
                    self.vpn.set_started(region.as_str().filter(|r| !r.is_empty()).map(String::from));
                }
                Ok(json!({ "region": self.vpn.started() }))
            }
            _ => Err(format!("unknown call to the app: {method}")),
        }
    }

    /// `host_call` for the engine's process bridge.
    pub fn host_calls(self: &std::sync::Arc<Self>) -> std::sync::Arc<dyn Fn(&str, &Value) -> Result<Value, String> + Send + Sync> {
        let control = std::sync::Arc::clone(self);
        std::sync::Arc::new(move |method, params| control.host_call(method, params))
    }
}

/// `user:password` put into a proxy's address for one request; never saved or shown.
pub(super) fn with_sign_in(endpoint: &str, secret: Option<&str>) -> String {
    let Some((user, password)) = secret.and_then(|s| s.split_once(':')).filter(|_| !endpoint.is_empty()) else { return endpoint.into() };
    let whole = if endpoint.contains("://") { endpoint.to_owned() } else { format!("http://{endpoint}") };
    let Ok(mut url) = url::Url::parse(&whole) else { return endpoint.into() };
    // `Url` escapes what needs it.
    if url.set_username(user).is_err() || url.set_password(Some(password)).is_err() {
        return endpoint.into();
    }
    url.to_string().trim_end_matches('/').to_owned()
}

/// The way through a proxy of this kind. A SOCKS proxy also finds the names, so none is asked for outside it.
pub(super) fn through(kind: &str, endpoint: &str) -> Result<Way, String> {
    let proxy = match kind {
        _ if endpoint.is_empty() => return Err(format!("route kind '{kind}' has no endpoint to proxy through")),
        "http_proxy" if endpoint.contains("://") => endpoint.to_owned(),
        "http_proxy" => format!("http://{endpoint}"),
        "socks5" | "docker_socks5" => match endpoint.split_once("://") {
            Some(("socks5", rest)) => format!("socks5h://{rest}"),
            Some(_) => endpoint.to_owned(),
            None => format!("socks5h://{endpoint}"),
        },
        _ => return Err(format!("route kind '{kind}' is not supported for proxied requests")),
    };
    Ok(Way::plain(Some(proxy)))
}

#[cfg(test)]
#[path = "route_rpc_tests.rs"]
mod tests;

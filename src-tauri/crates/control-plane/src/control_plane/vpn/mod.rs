//! VPN apps on this computer, and which route everything uses.

mod accounts;
mod active;
pub(crate) mod adapters;
pub(in crate::control_plane) mod api;
pub(crate) mod expressvpn;
pub(crate) mod key_exchange;
mod places;
pub(crate) mod program;
mod rotate;
mod sign_in;
pub(crate) mod tailscale;
mod tor;

pub(crate) use active::settle_settings;

use super::route_health::NoCheck;
use super::router::{RouteDecision, RustControlPlane};
use super::store::RustTaskStore;
use program::Programs;
use serde_json::{json, Value};
use std::collections::VecDeque;
use std::sync::{Mutex, MutexGuard};
use std::time::{Duration, Instant};

pub(super) const CALLS: &[&str] = &[
    "vpn_connect", "vpn_disconnect", "vpn_status", "vpn_detect_adapters", "vpn_apps_state", "tailscale_status", "tailscale_set_exit_node",
    "expressvpn_status", "expressvpn_login", "expressvpn_logout", "expressvpn_install", "expressvpn_connect", "expressvpn_disconnect",
    "tor_detect", "tor_rotate_circuit", "route_list_active_pool", "route_next_healthy", "vpn_rotate",
    "provider_account_login", "provider_account_refresh", "provider_account_logout",
];
/// These touch neither the active route nor ExpressVPN, whose program a running engine may be asking.
const ALWAYS: &[&str] = &["vpn_detect_adapters", "tailscale_status", "tailscale_set_exit_node", "tor_detect"];

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex.lock().unwrap_or_else(|poisoned| poisoned.into_inner())
}

/// The routes and addresses used last, the newest at the end.
#[derive(Default)]
pub(crate) struct Used {
    pub routes: Mutex<VecDeque<String>>,
    pub addresses: Mutex<VecDeque<String>>,
}

/// Put a name at the end of a short list of the newest.
fn note_in(list: &mut VecDeque<String>, name: &str) {
    if name.is_empty() {
        return;
    }
    list.retain(|old| old != name);
    list.push_back(name.to_owned());
    if list.len() > 32 {
        list.pop_front();
    }
}

impl Used {
    pub fn note(&self, route: Option<&str>, address: Option<&str>) {
        for (list, value) in [(&self.routes, route), (&self.addresses, address)] {
            note_in(&mut lock(list), value.unwrap_or_default());
        }
    }
}

pub(crate) struct VpnApps {
    pub programs: Programs,
    pub used: Used,
    /// The ExpressVPN location this app connected. Only that one is disconnected again.
    started: Mutex<Option<String>>,
    express: Mutex<Option<(Instant, Value)>>,
    /// ExpressVPN locations and Tailscale exit nodes used last.
    places: Mutex<VecDeque<String>>,
    /// Held during a move to another route.
    moving: Mutex<()>,
    last_move: Mutex<rotate::Last>,
}

impl VpnApps {
    pub fn new(programs: Programs) -> Self {
        Self { programs, used: Used::default(), started: Mutex::default(), express: Mutex::default(), places: Mutex::default(), moving: Mutex::default(), last_move: Mutex::default() }
    }

    pub fn started(&self) -> Option<String> {
        lock(&self.started).clone()
    }

    pub fn set_started(&self, region: Option<String>) {
        *lock(&self.started) = region;
    }

    /// One look answers for every saved location checked within a few seconds.
    pub fn express_now(&self, fresh: bool) -> Value {
        let mut last = lock(&self.express);
        if let Some((_, status)) = last.as_ref().filter(|(at, _)| !fresh && at.elapsed() < Duration::from_secs(5)) {
            return status.clone();
        }
        let status = expressvpn::status(&self.programs, false, true);
        *last = Some((Instant::now(), status.clone()));
        status
    }
}

impl RustControlPlane {
    pub(super) fn try_handle_vpn(&self, store: &RustTaskStore, method: &str, params: &Value, python_running: bool) -> Result<RouteDecision, String> {
        if python_running && !ALWAYS.contains(&method) {
            return Ok(RouteDecision::ForwardToPython { reason: "engine_holds_the_active_route" });
        }
        let programs = &self.vpn.programs;
        let id = || params["profile_id"].as_str().map(str::trim).filter(|id| !id.is_empty()).ok_or("profile_id is required");
        let checked = |answer: Result<Value, NoCheck>| match answer {
            Ok(answer) => Ok(RouteDecision::Handled(answer)),
            Err(NoCheck::Engine(reason)) => Ok(RouteDecision::ForwardToPython { reason }),
            Err(NoCheck::Failed(why)) => Err(why),
        };
        let answer = match method {
            "vpn_connect" => return checked(self.vpn_connect(store, id()?)),
            "vpn_disconnect" => self.vpn_disconnect(store)?,
            "vpn_status" => self.vpn_status(store)?,
            "vpn_detect_adapters" => json!({ "adapters": adapters::listed() }),
            "vpn_apps_state" => {
                let mut names: Vec<String> = adapters::connected().into_iter().map(|a| a.name).collect();
                names.sort();
                json!({ "adapters": names, "expressvpn": expressvpn::state(programs) })
            }
            "tailscale_status" => tailscale::status(programs),
            "tailscale_set_exit_node" => {
                tailscale::set_exit_node(programs, params["node"].as_str().unwrap_or_default(), params["allow_lan"] != false)?
            }
            "expressvpn_status" => expressvpn::status(programs, true, false),
            "expressvpn_login" => expressvpn::log_in(programs, params["activation_code"].as_str().unwrap_or_default())?,
            "expressvpn_logout" => expressvpn::log_out(programs)?,
            "expressvpn_install" => expressvpn::install()?,
            "expressvpn_connect" => expressvpn::connect(programs, params["region"].as_str())?,
            "expressvpn_disconnect" => {
                let after = expressvpn::disconnect(programs)?;
                self.vpn.set_started(None);
                after
            }
            "tor_detect" => tor::detect(),
            "route_next_healthy" | "vpn_rotate" => return checked(self.next_route(store, params)),
            "provider_account_login" | "provider_account_refresh" | "provider_account_logout" => return checked(self.vpn_account(store, method, params)),
            "tor_rotate_circuit" => return checked(self.new_tor_circuit(store, id()?)),
            _ => {
                let mut pool = Vec::new();
                for route in store.list_route_profiles()?.into_iter().filter(|r| r["enabled"] != false) {
                    pool.push(match self.check_route(store, route["id"].as_str().unwrap_or_default()) {
                        Ok(health) => json!({ "profile": route, "healthy": health["healthy"], "public_ip": health["public_ip"] }),
                        Err(NoCheck::Failed(why)) => json!({ "profile": route, "healthy": false, "error": why }),
                        Err(NoCheck::Engine(reason)) => return Ok(RouteDecision::ForwardToPython { reason }),
                    });
                }
                json!(pool)
            }
        };
        Ok(RouteDecision::Handled(answer))
    }

    /// Another user name makes Tor take another way through its network.
    fn new_tor_circuit(&self, store: &RustTaskStore, id: &str) -> Result<Value, NoCheck> {
        if !self.secrets.available() {
            return Err(NoCheck::Engine("keychain_needs_python"));
        }
        self.renew_tor(store, id).map_err(NoCheck::Failed)?;
        Ok(json!({ "rotated": true, "profile_id": id, "health": self.check_route_now(store, id, None)? }))
    }

    pub(super) fn renew_tor(&self, store: &RustTaskStore, id: &str) -> Result<Value, String> {
        let mut route = store.get_route_profile(id)?.ok_or_else(|| format!("route profile '{id}' not found"))?;
        let sign_in = tor::new_sign_in()?;
        match route["credential_ref"].as_str().filter(|r| !r.is_empty()) {
            Some(reference) => self.secrets.set(&super::keychain::name_of(reference)?, &sign_in)?,
            None => {
                route["credential_ref"] = json!(self.secrets.put(&sign_in, "proxy", None)?);
                super::wave4_rpc::handle_route_save(store, &route)?;
            }
        }
        Ok(route)
    }
}

#[cfg(test)]
#[path = "vpn_tests.rs"]
mod tests;

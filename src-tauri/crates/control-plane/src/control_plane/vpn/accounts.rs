//! Signing in to a VPN provider, refreshing its locations and signing out. All locations of one account share a key.

use super::active::{active, log};
use super::api::{text, Api};
use super::sign_in::{self, PROVIDERS};
use crate::archive::ranges::Web;
use crate::control_plane::keychain::name_of;
use crate::control_plane::route_health::NoCheck;
use crate::control_plane::router::RustControlPlane;
use crate::control_plane::store::RustTaskStore;
use crate::control_plane::wave4_rpc::handle_route_save;
use serde_json::{json, Value};

impl RustControlPlane {
    pub(super) fn vpn_account(&self, store: &RustTaskStore, method: &str, params: &Value) -> Result<Value, NoCheck> {
        let provider = text(&params["provider"]).unwrap_or_else(|| "mullvad".into()).to_lowercase();
        if !PROVIDERS.contains(&provider.as_str()) {
            return Err(format!("native sign-in is not supported for provider '{provider}'").into());
        }
        if !self.secrets.available() {
            return Err(NoCheck::Engine("keychain_needs_python"));
        }
        let start = format!("wg-{provider}-");
        let filled = |route: &Value, key: &str| route[key].as_str().is_some_and(|v| !v.is_empty());
        let old: Vec<Value> = store.list_route_profiles()?.into_iter()
            .filter(|r| r["id"].as_str().is_some_and(|id| id.starts_with(&start)) && filled(r, "peer_public_key") && filled(r, "credential_ref")).collect();
        let kept = old.first().and_then(|route| route["credential_ref"].as_str()).map(String::from);
        if method == "provider_account_logout" {
            return self.vpn_sign_out(store, &provider, &old, kept);
        }
        let web = self.web_for_sign_in(store)?;
        let api = Api(&web);
        let before = kept.as_deref().map(|reference| self.device(reference)).transpose()?.flatten();
        let login = method == "provider_account_login";
        let mut device = match (login, before) {
            (true, before) => {
                if let Some(before) = &before {
                    self.give_back(&api, &provider, before); // some accounts allow only a few devices
                }
                sign_in::register(&api, &provider, params)?
            }
            (false, Some(device)) => device,
            (false, None) => return Err(format!("not signed in to {provider}").into()),
        };
        // Kept before anything else can fail: the provider counts this device already. The old entry is written over,
        // so the locations saved earlier go on working with the new key.
        let reference = match &kept {
            Some(reference) if login => {
                self.secrets.set(&name_of(reference)?, &device.to_string())?;
                reference.clone()
            }
            Some(reference) => reference.clone(),
            None => self.secrets.put(&device.to_string(), "wireguard_device", None)?,
        };
        for route in &old {
            self.forget_tunnel(route);
        }
        let asked = device.clone();
        let fresh = sign_in::routes(&api, &provider, &mut device).and_then(|routes| {
            if routes.is_empty() { Err(format!("{provider} named no locations").into()) } else { Ok(routes) }
        });
        if device != asked {
            self.secrets.set(&name_of(&reference)?, &device.to_string())?;
        }
        let fresh = match fresh {
            Ok(fresh) => fresh,
            Err(why) => {
                if kept.is_none() {
                    self.give_back(&api, &provider, &device);
                    self.secrets.delete(&name_of(&reference)?)?;
                }
                return Err(why);
            }
        };
        for route in &fresh {
            let mut route = route.clone();
            route["credential_ref"] = json!(reference);
            handle_route_save(store, &route)?;
        }
        for route in old.iter().filter(|route| !fresh.iter().any(|new| new["id"] == route["id"])) {
            self.remove_location(store, route)?;
        }
        Ok(json!({ "locations": fresh.len(), "device_name": device["device_name"] }))
    }

    fn vpn_sign_out(&self, store: &RustTaskStore, provider: &str, old: &[Value], kept: Option<String>) -> Result<Value, NoCheck> {
        let now = active(store)?;
        if old.iter().any(|route| route["id"] == now.as_str()) {
            store.set_setting("active_route_profile", &json!("direct"))?;
        }
        old.iter().for_each(|route| self.forget_tunnel(route));
        if let Some(reference) = &kept {
            match (self.device(reference), self.web_for_sign_in(store)) {
                (Ok(Some(device)), Ok(web)) => self.give_back(&Api(&web), provider, &device),
                (Ok(None), _) => {}
                (Err(why), _) => self.left(provider, &why),
                (_, Err(NoCheck::Engine(reason))) => self.left(provider, reason),
                (_, Err(NoCheck::Failed(why))) => self.left(provider, &why),
            }
        }
        for route in old {
            self.remove_location(store, route)?;
        }
        if let Some(reference) = kept {
            self.secrets.delete(&name_of(&reference)?)?;
        }
        Ok(json!({ "removed": old.len() }))
    }

    /// Sign-ins and lists use the connection everything uses now.
    fn web_for_sign_in(&self, store: &RustTaskStore) -> Result<Web, NoCheck> {
        match self.direct.way_for(store, None)? {
            Ok(way) => Ok(Web::new(way)?),
            Err(reason) => Err(NoCheck::Engine(reason)),
        }
    }

    fn device(&self, reference: &str) -> Result<Option<Value>, String> {
        let Some(secret) = self.secrets.resolve(reference)?.filter(|s| !s.is_empty()) else { return Ok(None) };
        // The text is a secret, so the reason stays out of the message.
        serde_json::from_str(&secret).map(Some).map_err(|_| "the saved sign-in cannot be read; sign in again".into())
    }

    /// Signing out here goes on when the provider cannot be told.
    fn give_back(&self, api: &Api, provider: &str, device: &Value) {
        match sign_in::unregister(api, device) {
            Ok(()) => {}
            Err(NoCheck::Engine(reason)) => self.left(provider, reason),
            Err(NoCheck::Failed(why)) => self.left(provider, &why),
        }
    }

    fn left(&self, provider: &str, why: &str) {
        log(&self.dev_log(), "WARN", "[VPN_DEVICE_LEFT] The device may still be listed on the account", json!({ "provider": provider, "reason": why }));
    }

    fn forget_tunnel(&self, route: &Value) {
        let id = route["id"].as_str().unwrap_or_default();
        self.tunnels.stop(id);
        self.route_checks.forget(id);
    }

    fn remove_location(&self, store: &RustTaskStore, route: &Value) -> Result<(), String> {
        let id = route["id"].as_str().unwrap_or_default();
        store.with_conn(|c| c.execute("DELETE FROM route_profiles WHERE id=?1", [id]).map(drop).map_err(|e| e.to_string()))
    }
}

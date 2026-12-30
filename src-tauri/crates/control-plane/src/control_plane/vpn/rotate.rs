//! "Next best": another way out with another address. ExpressVPN, Tailscale and Tor move within themselves; otherwise
//! the next working route is taken, unused ones and other countries first.

use super::active::{active, log};
use super::{expressvpn, lock, tailscale};
use crate::control_plane::direct_transfer::may_go_direct;
use crate::control_plane::route_health::NoCheck;
use crate::control_plane::router::RustControlPlane;
use crate::control_plane::store::RustTaskStore;
use crate::control_plane::wave4_rpc::{handle_route_save, now_secs};
use serde_json::{json, Value};
use std::collections::VecDeque;

const LOOKED_AT: usize = 8;

/// What this move may do.
pub(super) struct Rules {
    pub proxies: bool,
    pub direct: bool,
    /// Also make the new route the one everything uses.
    pub activate: bool,
    /// Move a VPN app, which changes the connection of the whole computer.
    pub system_vpn: bool,
}

/// The last finished move: how many there were, the route it left, whether it was for everything, and the answer.
#[derive(Default)]
pub(crate) struct Last(u64, String, bool, Value);

/// The first word of a place, which is its country in every list.
fn country(place: &str) -> String {
    let low = place.to_lowercase();
    let mut rest = low.as_str();
    if let Some((_, after)) = ["wg-", "sys-", "tor-"].iter().find_map(|start| low.strip_prefix(start)).and_then(|named| named.split_once('-')) {
        rest = after;
    }
    let rest = rest.strip_prefix("smart").map(str::trim_start).and_then(|r| r.strip_prefix('(')).unwrap_or(rest);
    rest.split(|c: char| c.is_whitespace() || "·-_/(),".contains(c)).find(|word| word.chars().count() >= 2).unwrap_or_default().to_owned()
}

fn pretty(place: &str) -> String {
    const SHORT: [&str; 15] = ["usa", "uk", "uae", "hk", "sg", "jp", "de", "fr", "nl", "ch", "se", "au", "ca", "nz", "kr"];
    let words = place.split(['-', '_', ' ']).filter(|word| !word.is_empty()).map(|word| {
        // "(via" keeps its bracket.
        let at = word.find(|c: char| c.is_ascii_alphabetic()).unwrap_or(0);
        let (before, name) = word.split_at(at);
        if SHORT.contains(&name.trim_end_matches(|c: char| !c.is_ascii_alphabetic()).to_lowercase().as_str()) {
            return format!("{before}{}", name.to_uppercase());
        }
        let mut letters = name.chars();
        letters.next().map_or(word.to_owned(), |first| format!("{before}{}{}", first.to_uppercase(), letters.as_str().to_lowercase()))
    });
    words.collect::<Vec<_>>().join(" ")
}

/// Never used comes first (-1), then the longest ago.
fn age(used: &VecDeque<String>, name: &str) -> i64 {
    used.iter().position(|old| old == name).map_or(-1, |at| at as i64)
}

fn moved(route: &Value, before: Option<&str>, how: &str, health: Value) -> Value {
    let now = health["public_ip"].as_str();
    json!({ "route": route, "previous_ip": before, "new_ip": now, "ip_changed": now.is_some() && now != before, "strategy": how, "health": health })
}

/// Healthy, and seen from another address than before as far as that is known.
fn elsewhere(health: &Value, before: Option<&str>) -> Result<(), String> {
    if health["healthy"] != true {
        return Err(health["error"].as_str().unwrap_or("health check failed").to_owned());
    }
    if before.is_some() && health["public_ip"].as_str() == before {
        return Err("same exit IP".into());
    }
    Ok(())
}

impl RustControlPlane {
    fn skipped(&self, what: &str, why: &str) {
        log(&self.dev_log(), "INFO", "[VPN_ROTATE_SKIPPED] A way out was passed over", json!({ "candidate": what, "reason": why }));
    }

    pub(super) fn next_route(&self, store: &RustTaskStore, params: &Value) -> Result<Value, NoCheck> {
        let failed = NoCheck::Failed;
        let settings = store.get_settings().map_err(failed)?;
        let task = params["task_id"].as_str().map(str::trim).filter(|id| !id.is_empty());
        // For one download only that download moves: not the route of everything, nor the computer's VPN.
        let moving = task.map(|id| store.get_task(id)).transpose().map_err(failed)?.flatten();
        let current = match &moving {
            Some(task) => Some(task["route_profile_id"].as_str().filter(|r| !r.is_empty()).unwrap_or("direct").to_owned()),
            None => params["current"].as_str().filter(|r| !r.is_empty()).map(String::from),
        };
        let given = |key: &str, otherwise: bool| params[key].as_bool().unwrap_or(otherwise);
        let rules = Rules {
            proxies: given("include_proxies", settings["routes"]["switchIncludesProxies"] != false),
            direct: given("allow_direct", may_go_direct(&settings)),
            activate: task.is_none() && given("activate", true),
            system_vpn: task.is_none(),
        };
        let mut answer = self.rotate(store, current.as_deref(), &rules)?;
        if let (Some(id), Some(picked)) = (task, answer["route"]["id"].as_str().map(String::from)) {
            let other = answer["ip_changed"] == true || Some(picked.as_str()) != current.as_deref();
            if other && self.move_download(store, id, &picked).map_err(failed)? {
                answer["retried_task_id"] = json!(id);
            }
        }
        Ok(answer)
    }

    /// Put a stopped download on another route and start it again.
    fn move_download(&self, store: &RustTaskStore, id: &str, route: &str) -> Result<bool, String> {
        let before = store.get_task(id)?.map(|task| task["route_profile_id"].clone()).unwrap_or_default();
        // The state is asked in the same step, so a download that began meanwhile keeps its route.
        let changed = store.with_conn(|c| {
            c.execute("UPDATE tasks SET route_profile_id=?2, error=NULL, user_action=NULL, user_challenge_json=NULL, state='queued', revision=revision+1
                WHERE id=?1 AND state IN ('needs_user','failed','paused')", [id, route]).map_err(|e| e.to_string())
        })?;
        if changed == 0 {
            return Ok(false);
        }
        let told = json!({ "from_route": before, "to_route": route, "reason": "user_rotate_ip" }).to_string();
        store.with_conn(|c| {
            c.execute("INSERT INTO event_outbox (event_type, task_id, payload_json, created_at) VALUES ('TaskRouteRotated', ?1, ?2, ?3)", (id, told, now_secs()))
                .map(drop).map_err(|e| e.to_string())
        })?;
        store.bump_tasks_rev();
        let ask = json!({ "id": id });
        let decision = self.try_handle_native("download_task", &ask, false)?;
        if let crate::control_plane::router::RouteDecision::ForwardToPython { reason } = decision {
            log(&self.dev_log(), "INFO", "[VPN_ROTATE_TO_ENGINE] The Python engine takes the moved download", json!({ "task_id": id, "reason": reason }));
            self.direct.engine.get().ok_or("the download moved to another route, but the Python engine is not available to start it")?("download_task", ask)?;
        }
        Ok(true)
    }

    /// Those who leave one route at the same time share one move.
    fn rotate(&self, store: &RustTaskStore, current: Option<&str>, rules: &Rules) -> Result<Value, NoCheck> {
        let from = match current {
            Some(id) => id.to_owned(),
            None => active(store).map_err(NoCheck::Failed)?,
        };
        let seen = lock(&self.vpn.last_move).0;
        let _one_move = lock(&self.vpn.moving);
        {
            let last = lock(&self.vpn.last_move);
            if last.0 != seen && last.1 == from && last.2 == rules.activate && last.3["route"].is_object() {
                log(&self.dev_log(), "INFO", "[VPN_ROTATE_SHARED] Using the move that just finished", json!({ "from_route": from, "route_id": last.3["route"]["id"] }));
                return Ok(last.3.clone());
            }
        }
        let answer = self.rotate_now(store, &from, rules)?;
        *lock(&self.vpn.last_move) = Last(seen + 1, from, rules.activate, answer.clone());
        Ok(answer)
    }

    /// The address seen now, and whether that is the normal connection although a VPN is chosen.
    fn address_now(&self, store: &RustTaskStore, id: &str) -> Result<(Option<String>, bool), NoCheck> {
        let route = store.get_route_profile(id).map_err(NoCheck::Failed)?.unwrap_or_default();
        let app = route["kind"] == "system_vpn" || route["kind"] == "wireguard" && !crate::control_plane::tunnels::runs_here(&route);
        let mut off = app && !(self.direct.vpn_probe().up)(id);
        if !off {
            if let Some(ip) = self.last_address(id) {
                return Ok((Some(ip), false));
            }
            match self.check_route(store, id) {
                Ok(health) if health["healthy"] == true => return Ok((health["public_ip"].as_str().map(String::from), false)),
                Ok(_) | Err(NoCheck::Failed(_)) => off = app,
                Err(engine) => return Err(engine),
            }
        }
        if !off {
            return Ok((None, false)); // a tunnel or proxy that is down lets nothing out
        }
        Ok((self.check_route(store, "direct").ok().and_then(|h| h["public_ip"].as_str().map(String::from)), true))
    }

    fn rotate_now(&self, store: &RustTaskStore, from: &str, rules: &Rules) -> Result<Value, NoCheck> {
        let (before, off) = self.address_now(store, from)?;
        let direct = rules.direct && !off;
        if off {
            self.skipped("direct", "already exiting over direct connection while VPN is off");
        }
        if from != "direct" {
            self.vpn.used.note(Some(from), before.as_deref());
        }
        let (low, before) = (from.to_lowercase(), before.as_deref());
        let app = low.contains("expressvpn") || low.contains("tailscale");
        let inside = if app && !rules.system_vpn {
            self.skipped(from, "moving this VPN would change the connection of the whole computer");
            None
        } else if low.contains("expressvpn") {
            self.other_express(store, before, rules)?
        } else if low.starts_with("tor-") {
            self.other_circuit(store, from, before, rules)?
        } else if low.contains("tailscale") {
            self.other_exit_node(store, before, rules)?
        } else {
            None
        };
        match inside {
            Some(answer) => Ok(answer),
            None => self.other_route(store, from, before, &Rules { direct, ..*rules }),
        }
    }

    fn take(&self, store: &RustTaskStore, id: &str, health: &Value, rules: &Rules) -> Result<(), NoCheck> {
        if rules.activate {
            store.set_setting("active_route_profile", &json!(id)).map_err(NoCheck::Failed)?;
        }
        self.vpn.used.note(Some(id), health["public_ip"].as_str());
        log(&self.dev_log(), "INFO", "[VPN_ROTATE] Moved to another way out", json!({ "route_id": id, "active": rules.activate }));
        Ok(())
    }

    /// Save a VPN app's new place as a route and check it.
    fn new_place(&self, store: &RustTaskStore, id: &str, label: &str) -> Result<(Value, Value), NoCheck> {
        let route = handle_route_save(store, &json!({ "id": id, "kind": "system_vpn", "region": label, "enabled": true })).map_err(NoCheck::Failed)?;
        Ok((route, self.check_route_now(store, id, None)?))
    }

    fn other_express(&self, store: &RustTaskStore, before: Option<&str>, rules: &Rules) -> Result<Option<Value>, NoCheck> {
        let programs = &self.vpn.programs;
        let now = expressvpn::status(programs, true, false);
        let here = now["region"].as_str().unwrap_or_default().to_lowercase();
        let mut places: Vec<String> = now["regions"].as_array().into_iter().flatten().filter_map(|r| r.as_str().map(String::from)).collect();
        if now["logged_in"] != true || places.is_empty() {
            self.skipped("expressvpn", now["error"].as_str().unwrap_or("not signed in, or no locations"));
            return Ok(None);
        }
        let used = {
            let mut used = lock(&self.vpn.places);
            super::note_in(&mut used, &here);
            used.clone()
        };
        let home = country(&here);
        places.sort_by_cached_key(|place| {
            let low = place.to_lowercase();
            let last = age(&used, &low);
            (low == here || here.contains(&low), last >= 0, !home.is_empty() && country(&low) == home, last)
        });
        for place in places.iter().filter(|place| place.to_lowercase() != here).take(3) {
            let after = match expressvpn::connect(programs, Some(place)) {
                Ok(after) if after["connected"] == true => after,
                Ok(_) => {
                    self.skipped(place, "ExpressVPN did not connect");
                    continue;
                }
                Err(why) => {
                    self.skipped(place, &why);
                    continue;
                }
            };
            let label = format!("ExpressVPN · {}", pretty(after["region"].as_str().filter(|r| !r.is_empty()).unwrap_or(place)));
            let id = format!("sys-expressvpn-{}", expressvpn::slug(place));
            let (route, health) = self.new_place(store, &id, &label)?;
            if let Err(why) = elsewhere(&health, before) {
                self.skipped(&id, &why);
                continue;
            }
            self.take(store, &id, &health, rules)?;
            super::note_in(&mut lock(&self.vpn.places), &place.to_lowercase());
            return Ok(Some(moved(&route, before, "expressvpn_region_hop", health)));
        }
        Ok(None)
    }

    fn other_circuit(&self, store: &RustTaskStore, id: &str, before: Option<&str>, rules: &Rules) -> Result<Option<Value>, NoCheck> {
        if !self.secrets.available() {
            return Err(NoCheck::Engine("keychain_needs_python"));
        }
        if store.get_route_profile(id).map_err(NoCheck::Failed)?.is_none() {
            self.skipped(id, "the route is no longer configured");
            return Ok(None);
        }
        for _ in 0..2 {
            let route = self.renew_tor(store, id).map_err(NoCheck::Failed)?;
            let health = self.check_route_now(store, id, None)?;
            if let Err(why) = elsewhere(&health, before) {
                self.skipped(id, &why);
                continue;
            }
            self.take(store, id, &health, rules)?;
            return Ok(Some(moved(&route, before, "tor_circuit_rotate", health)));
        }
        Ok(None)
    }

    fn other_exit_node(&self, store: &RustTaskStore, before: Option<&str>, rules: &Rules) -> Result<Option<Value>, NoCheck> {
        let now = tailscale::status(&self.vpn.programs);
        let text = |node: &Value, key: &str| node[key].as_str().unwrap_or_default().to_owned();
        let mut nodes: Vec<&Value> = now["exit_nodes"].as_array().into_iter().flatten().filter(|n| n["online"] == true && n["active"] != true).collect();
        if now["running"] != true || nodes.is_empty() {
            self.skipped("tailscale", now["error"].as_str().unwrap_or("not running, or no other exit node is online"));
            return Ok(None);
        }
        let used = lock(&self.vpn.places).clone();
        nodes.sort_by_key(|node| age(&used, &text(node, "id")));
        for node in nodes.into_iter().take(3) {
            let place = [text(node, "city"), text(node, "name")].into_iter().find(|v| !v.is_empty()).unwrap_or_default();
            let target = [text(node, "ip"), text(node, "name")].into_iter().find(|v| !v.is_empty()).unwrap_or_default();
            if let Err(why) = tailscale::set_exit_node(&self.vpn.programs, &target, true) {
                self.skipped(&place, &why);
                continue;
            }
            let slug = Some(expressvpn::slug(&place)).filter(|s| !s.is_empty()).unwrap_or_else(|| "exit".into());
            let id = format!("sys-tailscale-{slug}");
            let (route, health) = self.new_place(store, &id, &format!("Tailscale · {place}"))?;
            if let Err(why) = elsewhere(&health, before) {
                self.skipped(&id, &why);
                continue;
            }
            self.take(store, &id, &health, rules)?;
            super::note_in(&mut lock(&self.vpn.places), &text(node, "id"));
            return Ok(Some(moved(&route, before, "tailscale_exit_hop", health)));
        }
        Ok(None)
    }

    fn other_route(&self, store: &RustTaskStore, from: &str, before: Option<&str>, rules: &Rules) -> Result<Value, NoCheck> {
        let routes = store.list_route_profiles().map_err(NoCheck::Failed)?;
        let place = |route: &Value| country(route["region"].as_str().filter(|r| !r.is_empty()).or(route["id"].as_str()).unwrap_or_default());
        let home = routes.iter().find(|r| r["id"] == from).map_or_else(|| country(from), place);
        let (used, addresses) = (lock(&self.vpn.used.routes).clone(), lock(&self.vpn.used.addresses).clone());
        let mut candidates = Vec::new();
        for route in routes.iter().filter(|r| r["enabled"] != false) {
            let (id, kind) = (route["id"].as_str().unwrap_or_default(), route["kind"].as_str().unwrap_or_default());
            let proxy = matches!(kind, "http_proxy" | "socks5" | "docker_socks5");
            let why = match kind {
                _ if id == from => "in use",
                _ if proxy && !rules.proxies => "proxies are left out of switching",
                "direct" if !rules.direct => "going without the VPN is turned off",
                _ => {
                    let rank = match kind {
                        "wireguard" | "system_vpn" => 0,
                        "socks5" | "docker_socks5" => 1,
                        "http_proxy" => 2,
                        _ => 3,
                    };
                    let last = age(&used, id);
                    candidates.push(((rank, last >= 0, !home.is_empty() && place(route) == home, last), id, route));
                    continue;
                }
            };
            self.skipped(id, why);
        }
        candidates.sort_by_key(|(order, ..)| *order);
        for (_, id, _) in candidates.iter().skip(LOOKED_AT) {
            self.skipped(id, "enough others were ahead of it");
        }
        let mut again = None;
        for (_, id, route) in candidates.into_iter().take(LOOKED_AT) {
            let health = match self.check_route_now(store, id, None) {
                Ok(health) => health,
                Err(NoCheck::Failed(why)) => {
                    self.skipped(id, &why);
                    continue;
                }
                Err(engine) => return Err(engine),
            };
            if let Err(why) = elsewhere(&health, before) {
                self.skipped(id, &why);
                continue;
            }
            if health["public_ip"].as_str().is_some_and(|ip| addresses.iter().any(|old| old == ip)) {
                self.skipped(id, "its address was used a short while ago");
                again.get_or_insert((id, route, health));
                continue;
            }
            again = Some((id, route, health));
            break;
        }
        let Some((id, route, health)) = again else {
            return Ok(json!({ "route": null, "previous_ip": before, "new_ip": null, "ip_changed": false, "strategy": "none" }));
        };
        self.take(store, id, &health, rules)?;
        Ok(moved(route, before, "pool_lru_distinct_ip", health))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn places_are_read_as_in_the_python_engine() {
        for (place, expected) in [("usa-new-york", "usa"), ("Smart (canada-vancouver)", "canada"), ("wg-mullvad-se-sto", "se"), ("Sweden · Stockholm", "sweden"), ("", "")] {
            assert_eq!(country(place), expected, "{place}");
        }
        assert_eq!(pretty("usa-new-york"), "USA New York");
        assert_eq!(pretty("india-(via-uk)"), "India (Via UK)");
    }
}

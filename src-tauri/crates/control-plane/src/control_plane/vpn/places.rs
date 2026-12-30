//! Every location of a provider as a route: one per city, on its least busy server.

use super::api::{number, text, Api};
use serde_json::{json, Value};
use std::collections::BTreeMap;

pub(super) const OWN_AGENT: (&str, &str) = ("User-Agent", "MossDL/0.3");
const AIRVPN_KEY: &str = "PyLCXAQT8KkM4T+dUsOQfn+Ub3pGxfGlxkIApuig+hk=";

fn slug(place: &str) -> String {
    let mut out = String::new();
    for letter in place.to_lowercase().chars() {
        let letter = if letter.is_alphanumeric() { letter } else { '-' };
        if letter != '-' || !out.ends_with('-') {
            out.push(letter);
        }
    }
    out.trim_matches('-').to_owned()
}

fn slug_or(place: &str) -> String {
    Some(slug(place)).filter(|s| !s.is_empty()).unwrap_or_else(|| "location".into())
}

fn region(country: &str, city: &str) -> String {
    format!("{country} · {city}").trim_matches([' ', '·']).to_owned()
}

fn route(provider: &str, place: &str, endpoint: String, region: String, key: &str) -> Value {
    json!({ "id": format!("wg-{provider}-{place}"), "kind": "wireguard", "tunnel": "core", "endpoint": endpoint, "region": region, "peer_public_key": key, "enabled": true })
}

fn list(value: &Value) -> impl Iterator<Item = &Value> {
    value.as_array().into_iter().flatten()
}

/// The first with the least load for every country and city, sorted by them.
#[derive(Default)]
struct Best(BTreeMap<(String, String), (i64, String, String)>);

impl Best {
    fn offer(&mut self, country: Option<String>, city: Option<String>, load: &Value, endpoint: String, key: String) {
        let Some(country) = country else { return };
        let (at, load) = ((country, city.unwrap_or_default()), number(load, 100.0) as i64);
        if self.0.get(&at).is_none_or(|(known, ..)| load < *known) {
            self.0.insert(at, (load, endpoint, key));
        }
    }

    fn routes(self, provider: &str) -> Vec<Value> {
        self.0.into_iter().map(|((country, city), (_, endpoint, key))| {
            route(provider, &slug_or(&format!("{country}-{city}")), endpoint, region(&country, &city), &key)
        }).collect()
    }
}

fn by_region(mut routes: Vec<Value>) -> Vec<Value> {
    let mut seen = std::collections::HashSet::new();
    routes.retain(|r| seen.insert(r["id"].as_str().unwrap_or_default().to_owned()));
    routes.sort_by(|a, b| a["region"].as_str().cmp(&b["region"].as_str()));
    routes
}

/// The locations of a provider whose list needs no sign-in; None for the others.
pub(super) fn public(api: &Api, provider: &str, device: &Value) -> Result<Option<Vec<Value>>, String> {
    let get = |who: &str, url: &str| api.get(who, url, &[OWN_AGENT]);
    Ok(Some(match provider {
        "mullvad" => mullvad(&get("Mullvad", "https://api.mullvad.net/public/relays/wireguard/v2")?),
        "ivpn" => ivpn(&get("IVPN", "https://api.ivpn.net/v5/servers.json")?),
        "nordvpn" => {
            let url = "https://api.nordvpn.com/v1/servers?limit=0&filters[servers_technologies][identifier]=wireguard_udp";
            nordvpn(&api.get("NordVPN", url, &[OWN_AGENT, ("Accept-Encoding", "gzip")])?)
        }
        "pia" => {
            let reply = api.ask("GET", "https://serverlist.piaservers.net/vpninfo/servers/v6", &[], super::api::Body::Empty)?;
            if !reply.ok() {
                return Err(format!("PIA: the list of servers is not available (HTTP {})", reply.status));
            }
            // A signature follows the first line.
            pia(&serde_json::from_str(reply.text.lines().next().unwrap_or("{}")).map_err(|_| "PIA: the list of servers cannot be read")?)
        }
        "airvpn" => airvpn(&get("AirVPN", "https://airvpn.org/api/status/")?),
        "surfshark" => surfshark(&get("Surfshark", "https://api.surfshark.com/v4/server/clusters/generic")?),
        "ovpn" => ovpn(&get("OVPN", "https://www.ovpn.com/v2/api/client/entry")?),
        "windscribe" => windscribe(&get("Windscribe", "https://assets.windscribe.com/serverlist/mob-v2/1/89941628")?),
        "warp" => {
            let told = |key: &str, otherwise: &str| text(&device[key]).unwrap_or_else(|| otherwise.into());
            let (endpoint, key) = (told("endpoint", super::sign_in::WARP_ENDPOINT), told("peer_public_key", super::sign_in::WARP_KEY));
            vec![route("warp", "anycast", endpoint, "Cloudflare Anycast (Nearest Edge)".into(), &key)]
        }
        _ => return Ok(None),
    }))
}

fn mullvad(data: &Value) -> Vec<Value> {
    let mut best: BTreeMap<&str, &Value> = BTreeMap::new();
    for relay in list(&data["wireguard"]["relays"]) {
        let Some(at) = relay["location"].as_str().filter(|_| relay["active"] == true) else { continue };
        if text(&relay["public_key"]).is_none() || text(&relay["ipv4_addr_in"]).is_none() {
            continue;
        }
        let weight = |r: &Value| r["weight"].as_i64().unwrap_or(0);
        if best.get(at).is_none_or(|known| weight(relay) > weight(known)) {
            best.insert(at, relay);
        }
    }
    best.into_iter().map(|(code, relay)| {
        let place = &data["locations"][code];
        let label = region(place["country"].as_str().unwrap_or(code), place["city"].as_str().unwrap_or_default());
        route("mullvad", code, format!("{}:51820", relay["ipv4_addr_in"].as_str().unwrap_or_default()), label, relay["public_key"].as_str().unwrap_or_default())
    }).collect()
}

fn ivpn(data: &Value) -> Vec<Value> {
    by_region(list(&data["wireguard"]).filter_map(|gateway| {
        let hosts = list(&gateway["hosts"]).filter(|h| text(&h["host"]).is_some() && text(&h["public_key"]).is_some());
        let best = hosts.min_by(|a, b| number(&a["load"], 50.0).total_cmp(&number(&b["load"], 50.0)))?;
        let code = text(&gateway["country_code"]).unwrap_or_default();
        let city = text(&gateway["city"]).or_else(|| text(&gateway["gateway"])).unwrap_or_default();
        let country = text(&gateway["country"]).unwrap_or_else(|| code.to_uppercase());
        let endpoint = format!("{}:2049", best["host"].as_str()?);
        Some(route("ivpn", &slug(&format!("{code}-{city}")), endpoint, region(&country, &city), best["public_key"].as_str()?))
    }).collect())
}

fn nordvpn(data: &Value) -> Vec<Value> {
    let mut best = Best::default();
    for server in list(data).filter(|s| s["status"] == "online") {
        let technology = list(&server["technologies"]).find(|t| t["identifier"] == "wireguard_udp");
        let key = technology.and_then(|t| list(&t["metadata"]).find(|m| m["name"] == "public_key")).and_then(|m| text(&m["value"]));
        let (Some(station), Some(key)) = (text(&server["station"]), key) else { continue };
        let country = &server["locations"][0]["country"];
        best.offer(text(&country["name"]), text(&country["city"]["name"]), &server["load"], format!("{station}:51820"), key);
    }
    best.routes("nordvpn")
}

fn pia(data: &Value) -> Vec<Value> {
    by_region(list(&data["regions"]).filter(|r| r["offline"] != true).filter_map(|place| {
        let server = &place["servers"]["wg"][0];
        let (ip, name) = (text(&server["ip"])?, text(&server["cn"])?);
        let id = text(&place["id"]).unwrap_or_default().to_lowercase();
        let label = text(&place["name"]).unwrap_or_else(|| id.clone());
        // The name on the server's certificate, until a connection asks for the real key.
        Some(route("pia", &id, format!("{ip}:1337"), label, &format!("pia-cn:{name}")))
    }).collect())
}

pub(super) fn ipvanish(data: &Value) -> Vec<Value> {
    let mut best = Best::default();
    let servers = if data.is_array() { data } else { &data["servers"] };
    for server in list(servers).filter(|s| matches!(s["maintenance"], Value::Null | Value::Bool(false))) {
        let (Some(name), Some(ip)) = (text(&server["name"]), text(&server["ip_address"])) else { continue };
        best.offer(text(&server["country"]), text(&server["city"]), &server["capacity"], format!("{ip}:51820"), format!("ipv-host:{name}"));
    }
    best.routes("ipvanish")
}

fn airvpn(data: &Value) -> Vec<Value> {
    let mut best = Best::default();
    for server in list(&data["servers"]).filter(|s| s["health"].as_str().unwrap_or("ok").eq_ignore_ascii_case("ok")) {
        let Some(ip) = ["ip_v4_in3", "ip_v4_in4", "ip_v4_in1"].iter().find_map(|key| text(&server[*key])) else { continue };
        best.offer(text(&server["country_name"]), text(&server["location"]), &server["currentload"], format!("{ip}:1637"), AIRVPN_KEY.into());
    }
    best.routes("airvpn")
}

fn surfshark(data: &Value) -> Vec<Value> {
    let mut best = Best::default();
    for server in list(data) {
        let (Some(host), Some(key)) = (text(&server["connectionName"]), text(&server["pubKey"])) else { continue };
        best.offer(text(&server["country"]), text(&server["location"]), &server["load"], format!("{host}:51820"), key);
    }
    best.routes("surfshark")
}

fn ovpn(data: &Value) -> Vec<Value> {
    let mut routes: Vec<Value> = list(&data["datacenters"]).filter_map(|center| {
        let servers = list(&center["servers"]).filter(|s| s["online"] != false && text(&s["ip"]).is_some() && text(&s["public_key"]).is_some());
        let best = servers.min_by_key(|s| number(&s["load"], 100.0) as i64)?;
        let port = best["wireguard_ports"][0].as_i64().unwrap_or(9929);
        let country = text(&center["country_name"]).or_else(|| text(&center["country"])).unwrap_or_default();
        let city = text(&center["city"]).or_else(|| text(&center["slug"])).unwrap_or_default();
        let place = slug_or(&text(&center["slug"]).unwrap_or_else(|| format!("{country}-{city}")));
        Some(route("ovpn", &place, format!("{}:{port}", best["ip"].as_str()?), region(&country, &city), best["public_key"].as_str()?))
    }).collect();
    routes.sort_by(|a, b| a["region"].as_str().cmp(&b["region"].as_str()));
    routes
}

fn windscribe(data: &Value) -> Vec<Value> {
    let ip = |node: &Value| ["ip2", "ip3", "ip"].iter().find_map(|key| text(&node[*key]));
    by_region(list(&data["data"]).flat_map(|country| {
        let name = text(&country["name"]).unwrap_or_default();
        list(&country["groups"]).filter_map(move |group| {
            let (key, city) = (text(&group["wg_pubkey"])?, text(&group["city"]).unwrap_or_default());
            let address = list(&group["nodes"]).find_map(ip)?;
            Some(route("windscribe", &slug_or(&format!("{name}-{city}")), format!("{address}:443"), region(&name, &city), &key))
        }).collect::<Vec<_>>()
    }).collect())
}

/// CyberGhost names its servers only to an account, country by country.
pub(super) fn cyberghost(country: &str, name: &str, servers: &Value) -> Vec<Value> {
    let mut best: BTreeMap<String, (f64, String)> = BTreeMap::new();
    let servers = [servers, &servers["items"], &servers["servers"]].into_iter().find(|v| v.as_array().is_some_and(|a| !a.is_empty())).unwrap_or(&Value::Null);
    for server in list(servers) {
        let Some(host) = text(&server["name"]) else { continue };
        let city = text(&server["city"]).or_else(|| text(&server["displayName"])).unwrap_or_else(|| name.into());
        let most = [&server["Max_Users"], &server["maxUsers"]].into_iter().map(|v| number(v, 0.0)).find(|n| *n != 0.0).unwrap_or(100.0).max(1.0);
        let load = [&server["totalusers"], &server["totalUsers"]].into_iter().map(|v| number(v, 0.0)).find(|n| *n != 0.0).unwrap_or(0.0) / most;
        if best.get(&city).is_none_or(|(known, _)| load < *known) {
            best.insert(city, (load, host));
        }
    }
    best.into_iter().map(|(city, (_, host))| {
        let host = format!("{host}.cg-dialup.net");
        route("cyberghost", &slug(&format!("{country}-{city}")), format!("{host}:1337"), region(name, &city), &format!("cg-host:{host}"))
    }).collect()
}

pub(super) fn sorted(routes: Vec<Value>) -> Vec<Value> {
    by_region(routes)
}

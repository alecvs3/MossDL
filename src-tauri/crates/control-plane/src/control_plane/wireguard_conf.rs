//! WireGuard .conf files as providers export them, and the settings a tunnel needs. The rules are those of
//! `engine/wireguard_conf.py` and `engine/wg_tunnels.py`.

use super::vpn::key_exchange;
use base64::engine::{general_purpose::GeneralPurposeConfig, GeneralPurpose};
use base64::{alphabet, Engine as _};
use serde_json::{json, Map, Value};
use std::net::Ipv4Addr;

const KEYS: &[&str] = &[
    "PrivateKey", "Address", "DNS", "MTU", "ListenPort", "Table", "FwMark", "PreUp", "PostUp", "PreDown", "PostDown",
    "SaveConfig", "PublicKey", "PresharedKey", "Endpoint", "AllowedIPs", "PersistentKeepalive",
];

/// A WireGuard key is 32 bytes in base64.
fn is_key(value: &str) -> bool {
    let engine = GeneralPurpose::new(&alphabet::STANDARD, GeneralPurposeConfig::new().with_decode_allow_trailing_bits(true));
    engine.decode(value).is_ok_and(|bytes| bytes.len() == 32)
}

type Section = Map<String, Value>;

fn text<'a>(section: &'a Section, key: &str) -> &'a str {
    section.get(key).and_then(Value::as_str).unwrap_or_default()
}

fn sections(conf: &str) -> (Section, Vec<Section>) {
    enum At { Nowhere, Interface, Peer }
    let (mut interface, mut peers, mut at) = (Section::new(), Vec::<Section>::new(), At::Nowhere);
    // Notepad saves a byte order mark; ';' starts a comment only at the start of a line.
    for raw in conf.trim_start_matches('\u{feff}').split(['\n', '\r']) {
        let line = raw.split('#').next().unwrap_or_default().trim();
        if line.is_empty() || line.starts_with(';') {
            continue;
        }
        if let Some(name) = line.strip_prefix('[').and_then(|l| l.strip_suffix(']')) {
            at = match name.trim().to_lowercase().as_str() {
                "interface" => At::Interface,
                "peer" => {
                    peers.push(Section::new());
                    At::Peer
                }
                _ => At::Nowhere,
            };
            continue;
        }
        let Some((key, value)) = line.split_once('=') else { continue };
        let section = match at {
            At::Nowhere => continue,
            At::Interface => &mut interface,
            At::Peer => peers.last_mut().expect("a [Peer] line was read"),
        };
        let (key, value) = (key.trim(), value.trim());
        let key = KEYS.iter().copied().find(|k| k.eq_ignore_ascii_case(key)).unwrap_or(key);
        let before = text(section, key);
        let value = if matches!(key, "Address" | "DNS" | "AllowedIPs") && !before.is_empty() { format!("{before}, {value}") } else { value.into() };
        section.insert(key.into(), value.into());
    }
    (interface, peers)
}

fn is_endpoint(endpoint: &str) -> bool {
    let endpoint = endpoint.trim();
    let parts = match endpoint.strip_prefix('[') {
        Some(rest) => rest.split_once("]:"),
        None => endpoint.rsplit_once(':'),
    };
    parts.is_some_and(|(host, port)| {
        !host.is_empty() && port.bytes().all(|b| b.is_ascii_digit()) && port.parse::<u16>().is_ok_and(|p| p > 0)
    })
}

/// What `route_import_wireguard` answers. The private key is part of it, so it is never logged.
pub(super) fn parse(conf: &str) -> Result<Value, String> {
    let (interface, peers) = sections(conf);
    let private = text(&interface, "PrivateKey");
    if private.is_empty() {
        return Err("WireGuard configuration missing PrivateKey in [Interface]".into());
    }
    if ["<", ">", "your-", "placeholder"].iter().any(|word| private.to_lowercase().contains(word)) {
        return Err("WireGuard PrivateKey is a placeholder. Please replace it with your actual WireGuard private key from your VPN provider.".into());
    }
    if !is_key(private) {
        return Err("WireGuard PrivateKey appears invalid. Must be a 44-character base64 key.".into());
    }
    let ipv4 = |entry: &str| entry.trim().split('/').next().unwrap_or_default().trim().parse::<Ipv4Addr>().is_ok();
    if !text(&interface, "Address").split(',').any(ipv4) {
        return Err("WireGuard configuration requires an IPv4 Address in [Interface]".into());
    }
    let first = peers.first().ok_or("WireGuard configuration missing [Peer] section")?;
    for (index, peer) in peers.iter().enumerate() {
        let at = format!("[Peer] #{}", index + 1);
        let (endpoint, public, shared) = (text(peer, "Endpoint"), text(peer, "PublicKey"), text(peer, "PresharedKey"));
        if endpoint.is_empty() {
            return Err(format!("WireGuard configuration missing Endpoint in {at}"));
        }
        if !is_endpoint(endpoint) {
            return Err(format!("WireGuard Endpoint in {at} must be host:port"));
        }
        if public.is_empty() {
            return Err(format!("WireGuard configuration missing PublicKey in {at}"));
        }
        if !is_key(public) {
            return Err(format!("WireGuard PublicKey in {at} appears invalid. Must be a 44-character base64 key."));
        }
        if !shared.is_empty() && !is_key(shared) {
            return Err(format!("WireGuard PresharedKey in {at} appears invalid. Must be a 44-character base64 key."));
        }
    }
    Ok(json!({
        "interface": interface, "peer": first, "endpoint": first.get("Endpoint"), "address": interface.get("Address"),
        "dns": interface.get("DNS"), "peers": peers, "allowed_ips": first.get("AllowedIPs"),
    }))
}

pub(super) fn split(value: &Value) -> Vec<&str> {
    value.as_str().unwrap_or_default().split(',').map(str::trim).filter(|part| !part.is_empty()).collect()
}

/// Why a tunnel's settings cannot be made here.
#[derive(Debug, PartialEq)]
pub(super) enum NoConfig {
    /// This provider hands out a key per connection (`vpn/key_exchange.rs`). With the account's device.
    Exchange(&'static str, Value),
    Broken(String),
}

/// The settings transfer-core starts a tunnel with: from the route's own .conf, or from an account's device key
/// and the location's server.
pub(super) fn tunnel_config(profile: &Value, secret: &str) -> Result<Value, NoConfig> {
    let broken = |why: String| NoConfig::Broken(why);
    let id = profile["id"].as_str().unwrap_or_default();
    if !secret.trim_start().starts_with('{') {
        let conf = parse(secret).map_err(broken)?;
        let (interface, peer) = (&conf["interface"], &conf["peer"]);
        let mut config = json!({
            "private_key": interface["PrivateKey"], "addresses": split(&interface["Address"]), "dns": split(&interface["DNS"]),
            "peer": { "public_key": peer["PublicKey"], "endpoint": peer["Endpoint"],
                      "preshared_key": peer["PresharedKey"].as_str().filter(|key| !key.is_empty()) },
        });
        let number = |value: &Value| value.as_str().and_then(|v| v.parse::<u32>().ok());
        if let Some(mtu) = number(&interface["MTU"]) {
            config["mtu"] = json!(mtu);
        }
        if let Some(seconds) = number(&peer["PersistentKeepalive"]) {
            config["peer"]["persistent_keepalive"] = json!(seconds);
        }
        return Ok(config);
    }
    // The text is a secret, so the reason stays out of the message.
    let device: Value = serde_json::from_str(secret).map_err(|_| broken(format!("the saved keys of {id:?} cannot be read")))?;
    let provider = device["provider"].as_str().unwrap_or_default();
    if let Some(name) = key_exchange::needed(provider, id) {
        return Err(NoConfig::Exchange(name, device));
    }
    let filled = |key: &str| profile[key].as_str().filter(|v| !v.is_empty());
    let (Some(public), Some(endpoint)) = (filled("peer_public_key"), filled("endpoint")) else {
        return Err(broken(format!("location {id:?} does not name its server")));
    };
    if device["private_key"].as_str().is_none() || !device["addresses"].is_array() {
        return Err(broken(format!("the saved keys of {id:?} are incomplete")));
    }
    let mut config = json!({
        "private_key": device["private_key"], "addresses": device["addresses"],
        "dns": if device["dns"].is_array() { device["dns"].clone() } else { json!([]) },
        "peer": { "public_key": public, "endpoint": endpoint },
    });
    if device["preshared_key"].as_str().is_some_and(|key| !key.is_empty()) {
        config["peer"]["preshared_key"] = device["preshared_key"].clone();
    }
    for key in ["persistent_keepalive", "reserved"] {
        if !device[key].is_null() {
            config["peer"][key] = device[key].clone();
        }
    }
    if !device["mtu"].is_null() {
        config["mtu"] = device["mtu"].clone();
    }
    Ok(config)
}

#[cfg(test)]
mod tests {
    use super::*;

    const KEY: &str = "yAnz5TF+lXXJte14tji3zlMNq+hd2rYUIgJBgB3fBmk=";

    #[test]
    fn an_account_location_uses_the_device_key_and_its_own_server() {
        let device = json!({ "private_key": KEY, "addresses": ["10.0.0.2/32"], "reserved": [1, 2, 3], "mtu": 1280 }).to_string();
        let place = json!({ "id": "wg-warp-x", "peer_public_key": KEY, "endpoint": "h.test:1" });
        let config = tunnel_config(&place, &device).unwrap();
        assert_eq!((&config["peer"]["reserved"], &config["mtu"], &config["dns"]), (&json!([1, 2, 3]), &json!(1280), &json!([])));
        assert!(matches!(tunnel_config(&json!({ "id": "wg-warp-x" }), &device), Err(NoConfig::Broken(_))));
        assert!(matches!(tunnel_config(&json!({ "id": "wg-pia-x" }), &device), Err(NoConfig::Exchange("pia", _))));
    }

    #[test]
    fn a_broken_secret_is_not_repeated_in_the_message() {
        let Err(NoConfig::Broken(why)) = tunnel_config(&json!({ "id": "a" }), "{\"private_key\": \"hidden") else { panic!("accepted") };
        assert!(!why.contains("hidden"));
    }
}

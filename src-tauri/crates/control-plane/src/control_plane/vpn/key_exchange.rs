//! PIA, CyberGhost and IPVanish give a key for each connection, asked for right before the tunnel starts. That goes
//! over the normal connection, as the tunnel's own first packets do.

use super::api::{base64, key_pair, text, with_mask, Api, Body};
use super::sign_in::{ipvanish_call, ipvanish_token, pia_fresh_token};
use crate::archive::ranges::{Way, Web};
use crate::control_plane::route_health::NoCheck;
use serde_json::{json, Value};

pub(crate) fn needed(provider: &str, route: &str) -> Option<&'static str> {
    ["pia", "cyberghost", "ipvanish"].into_iter().find(|name| provider == *name || route.starts_with(&format!("wg-{name}-")))
}

/// The settings of the tunnel. `device` changes when the account's token had to be renewed, and then has to be kept.
pub(in crate::control_plane) fn config(provider: &str, route: &Value, device: &mut Value) -> Result<Value, NoCheck> {
    let web = Web::new(Way::plain(None))?;
    let api = Api(&web);
    let endpoint = route["endpoint"].as_str().unwrap_or_default();
    let host = endpoint.rsplit_once(':').map_or(endpoint, |(host, _)| host);
    let named = route["peer_public_key"].as_str().unwrap_or_default();
    match provider {
        "pia" => {
            let (token, _) = pia_fresh_token(&api, device)?;
            let name = named.strip_prefix("pia-cn:").unwrap_or(host);
            let (private, public) = key_pair()?;
            let query = url::form_urlencoded::Serializer::new(String::new()).append_pair("pt", &token).append_pair("pubkey", &public).finish();
            let told = add_key("PIA", name, Some(host), &query, None)?;
            tunnel(&told, "PIA", &private, host, &["10.0.0.243"])
        }
        "cyberghost" => {
            let of = |key: &str| text(&device[key]).ok_or("CyberGhost: sign in again");
            let sign_in = format!("Basic {}", base64(format!("{}:{}", of("token")?, of("secret")?).as_bytes()));
            let (private, public) = key_pair()?;
            let query = url::form_urlencoded::Serializer::new(String::new()).append_pair("pubkey", &public).finish();
            let told = add_key("CyberGhost", host, None, &query, Some(&sign_in))?;
            tunnel(&told, "CyberGhost", &private, host, &["10.101.0.243"])
        }
        _ => {
            let server = named.strip_prefix("ipv-host:").unwrap_or(named);
            if server.is_empty() {
                return Err(format!("IPVanish route {} missing server hostname", route["id"]).into());
            }
            let token = ipvanish_token(&api, device)?;
            let (private, public) = key_pair()?; // a key that was used before is refused
            let asked = json!({ "server": server, "publickey": public, "UUID": device["client_uuid"], "allowlan": 0 });
            let told = ipvanish_call(&api, "POST", "/wireguard", "3.4", Some(&token), Some(asked))?;
            let (interface, peer) = (&told["config"]["Interface"], &told["config"]["Peer"]);
            let many = |value: &Value| if value.is_string() { json!([value]) } else { value.clone() };
            let (Some(key), Some(endpoint), false) = (text(&peer["PublicKey"]), text(&peer["Endpoint"]), interface["Address"].is_null()) else {
                return Err("IPVanish WireGuard provisioning returned incomplete config".into());
            };
            let dns = Some(many(&interface["DNS"])).filter(|dns| dns.as_array().is_some_and(|d| !d.is_empty())).unwrap_or(json!(["198.18.0.1", "198.18.0.2"]));
            Ok(json!({
                "private_key": private, "addresses": many(&interface["Address"]), "dns": dns, "mtu": 1360,
                "peer": { "public_key": key, "endpoint": endpoint, "persistent_keepalive": 25 },
            }))
        }
    }
}

/// Ask the VPN server itself. Its certificate is from the provider's own authority, which no system knows, so it is
/// not checked; that stays with this one request.
fn add_key(who: &str, name: &str, address: Option<&str>, query: &str, sign_in: Option<&str>) -> Result<Value, NoCheck> {
    let mut client = reqwest::Client::builder().no_proxy().danger_accept_invalid_certs(true).redirect(reqwest::redirect::Policy::none());
    if let Some(address) = address {
        let ip = address.trim_matches(['[', ']']).parse().map_err(|_| format!("{who}: the location has no usable address"))?;
        client = client.resolve(name, std::net::SocketAddr::new(ip, 1337));
    }
    let client = client.build().map_err(|e| e.without_url().to_string())?;
    let web = Web::with_client(client, Way::plain(None))?;
    let headers: Vec<(&str, &str)> = sign_in.map(|value| ("Authorization", value)).into_iter().collect();
    let reply = Api(&web).ask("GET", &format!("https://{name}:1337/addKey?{query}"), &headers, Body::Empty)?;
    if reply.status != 200 {
        return Err(format!("{who} addKey failed (HTTP {}): {}", reply.status, reply.start(200)).into());
    }
    let told = reply.json(who)?;
    if told["status"] != "OK" {
        return Err(format!("{who} addKey rejected: {}", text(&told["message"]).unwrap_or_else(|| reply.start(200))).into());
    }
    Ok(told)
}

fn tunnel(told: &Value, who: &str, private: &str, host: &str, dns: &[&str]) -> Result<Value, NoCheck> {
    let (Some(address), Some(key)) = (text(&told["peer_ip"]), text(&told["server_key"])) else {
        return Err(format!("{who} addKey returned an incomplete answer").into());
    };
    let port = told["server_port"].as_u64().filter(|port| *port > 0).unwrap_or(1337);
    let dns = if told["dns_servers"].as_array().is_some_and(|d| !d.is_empty()) { told["dns_servers"].clone() } else { json!(dns) };
    Ok(json!({
        "private_key": private, "addresses": [with_mask(&address, 32)], "dns": dns, "mtu": 1380,
        "peer": { "public_key": key, "endpoint": format!("{host}:{port}"), "persistent_keepalive": 25 },
    }))
}

#[cfg(test)]
mod tests {
    use super::super::api::STAND_IN;
    use super::*;
    use std::io::{BufRead, BufReader, Read, Write};
    use std::sync::{Arc, Mutex};

    /// Answers like the providers' servers and writes down what was asked.
    fn server() -> Arc<Mutex<Vec<String>>> {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        STAND_IN.set(Some(format!("http://{}", listener.local_addr().unwrap())));
        let asked = Arc::new(Mutex::new(Vec::new()));
        let seen = Arc::clone(&asked);
        std::thread::spawn(move || for stream in listener.incoming() {
            let mut stream = BufReader::new(stream.unwrap());
            let (mut head, mut length) = (String::new(), 0);
            while !head.ends_with("\r\n\r\n") {
                let from = head.len();
                assert!(stream.read_line(&mut head).unwrap() > 0);
                if let Some(value) = head[from..].to_lowercase().strip_prefix("content-length:") {
                    length = value.trim().parse().unwrap();
                }
            }
            let mut body = vec![0; length];
            stream.read_exact(&mut body).unwrap();
            let answer = match &head {
                h if h.contains("/api/client/v2/token") => json!({ "token": "new" }),
                h if h.contains("/addKey") => json!({ "status": "OK", "peer_ip": "10.5.1.2", "server_key": "K", "server_port": 1338 }),
                h if h.contains("/login") => json!({ "access_token": "new", "refresh_token": "r2" }),
                _ => json!({ "config": { "Interface": { "Address": "172.20.0.2/32", "DNS": "198.18.0.9" }, "Peer": { "PublicKey": "K", "Endpoint": "192.0.2.8:51820" } } }),
            }.to_string();
            seen.lock().unwrap().push(format!("{head}{}", String::from_utf8_lossy(&body)));
            write!(stream.get_mut(), "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{answer}", answer.len()).unwrap();
        });
        asked
    }

    #[test]
    fn every_connection_gets_a_key_of_its_own() {
        let asked = server();
        let route = json!({ "endpoint": "192.0.2.1:1337", "peer_public_key": "pia-cn:nyc401" });
        let mut device = json!({ "username": "me", "password": "pw", "token": "old", "token_fetched_at": 1.0 });
        let first = config("pia", &route, &mut device).unwrap_or_else(|_| panic!("no key"));
        assert_eq!((&first["peer"]["endpoint"], &first["peer"]["public_key"], &first["addresses"]), (&json!("192.0.2.1:1338"), &json!("K"), &json!(["10.5.1.2/32"])));
        assert_eq!(device["token"], "new", "an old token is renewed");
        let second = config("pia", &route, &mut device).unwrap_or_else(|_| panic!("no key"));
        assert_ne!(first["private_key"], second["private_key"]);
        let asked = asked.lock().unwrap();
        assert_eq!(asked.iter().filter(|a| a.contains("/token")).count(), 1, "and then used again");
        assert!(asked[1].starts_with("GET /nyc401:1337/addKey?pt=new&pubkey="), "{}", asked[1]);
    }

    #[test]
    fn cyberghost_and_ipvanish_sign_in_with_the_device() {
        let asked = server();
        let route = json!({ "endpoint": "sto-1.cg-dialup.net:1337", "peer_public_key": "cg-host:sto-1.cg-dialup.net" });
        let ghost = config("cyberghost", &route, &mut json!({ "token": "t", "secret": "s" })).unwrap_or_else(|_| panic!("no key"));
        assert_eq!(ghost["peer"]["endpoint"], "sto-1.cg-dialup.net:1338");
        assert!(asked.lock().unwrap()[0].to_lowercase().contains("authorization: basic ddpz"));
        let route = json!({ "endpoint": "192.0.2.8:51820", "peer_public_key": "ipv-host:nyc-a01" });
        let mut device = json!({ "access_token": "old", "refresh_token": "r", "access_expire_epoch": 1.0, "client_uuid": "u" });
        let vanish = config("ipvanish", &route, &mut device).unwrap_or_else(|_| panic!("no key"));
        assert_eq!((&device["access_token"], &device["refresh_token"]), (&json!("new"), &json!("r2")), "a renewed sign-in is handed back to be kept");
        assert_eq!((&vanish["dns"], &vanish["peer"]["endpoint"]), (&json!(["198.18.0.9"]), &json!("192.0.2.8:51820")));
        assert!(asked.lock().unwrap().last().unwrap().contains("nyc-a01"));
    }

    #[test]
    fn without_a_sign_in_there_is_no_key() {
        for provider in ["pia", "cyberghost", "ipvanish"] {
            assert!(matches!(config(provider, &json!({ "endpoint": "192.0.2.1:1", "peer_public_key": "x" }), &mut json!({})), Err(NoCheck::Failed(_))), "{provider}");
        }
    }
}

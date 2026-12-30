//! Signing in to a VPN provider: what comes back is the device this app is there, with its key. It is kept as one
//! secret, in the form the Python engine reads too.

use super::api::{base64, key_pair, text, with_mask, Api, Body, Reply};
use super::places;
use crate::control_plane::route_health::NoCheck;
use crate::control_plane::wave4_rpc::{new_uuid_v4, now_secs};
use crate::control_plane::wireguard_conf;
use serde_json::{json, Value};

pub(super) const WARP_ENDPOINT: &str = "engage.cloudflareclient.com:2408";
pub(super) const WARP_KEY: &str = "bmXOC+F1FxEMF9dyiK2H5/1SUtzH0JuVo51h2wPfgyo=";
const WARP: &str = "https://api.cloudflareclient.com/v0a2158";
const MULLVAD: &str = "https://api.mullvad.net";
const IVPN: &str = "https://api.ivpn.net";
const CYBERGHOST: &str = "https://v2-api.cyberghostvpn.com/v2";
const IPVANISH: &str = "https://api.ipvanish.com/api/v3";
const IPVANISH_KEY: &str = "619a91cf2e398a46dcc97bb961f3a23b";
const OVPN: &str = "https://www.ovpn.com/v4/api/keys";
const PIA_TOKEN_LASTS: f64 = 20.0 * 3600.0; // of 24 hours

pub(super) const PROVIDERS: &[&str] =
    &["mullvad", "warp", "ivpn", "nordvpn", "pia", "cyberghost", "ipvanish", "airvpn", "surfshark", "ovpn", "windscribe"];

type Answer<T> = Result<T, NoCheck>;

impl From<String> for NoCheck {
    fn from(why: String) -> Self {
        Self::Failed(why)
    }
}

impl From<&str> for NoCheck {
    fn from(why: &str) -> Self {
        Self::Failed(why.into())
    }
}

/// The site's own words from one of these fields, else all it said.
fn words(reply: &Reply, fields: &[&str]) -> String {
    let told = serde_json::from_str::<Value>(&reply.text).ok();
    told.and_then(|told| fields.iter().find_map(|field| text(&told[*field]))).unwrap_or_else(|| reply.start(400))
}

pub(super) fn register(api: &Api, provider: &str, params: &Value) -> Answer<Value> {
    let given = |keys: &[&str]| keys.iter().find_map(|key| text(&params[*key]));
    let both = |missing: &'static str| Ok::<_, NoCheck>((given(&["username"]).ok_or(missing)?, given(&["password"]).ok_or(missing)?));
    let conf = given(&["conf_text"]);
    if let ("ovpn", Some(conf)) | ("airvpn" | "surfshark" | "windscribe", Some(conf)) = (provider, &conf) {
        return Ok(from_conf(provider, conf)?);
    }
    match provider {
        "mullvad" => mullvad(api, &given(&["account_number"]).unwrap_or_default()),
        "warp" => warp(api),
        "ivpn" => {
            let account = given(&["account_number", "account_id"]).ok_or("IVPN account ID (e.g. i-XXXX-XXXX-XXXX) is required")?;
            ivpn(api, &account, params["force"] == true, given(&["totp", "confirmation"]))
        }
        "nordvpn" => nordvpn(api, &given(&["access_token", "account_number"]).ok_or("NordVPN Manual Access Token is required")?),
        "pia" => {
            let (name, password) = both("PIA username (pXXXXXXX) and password are required")?;
            let token = pia_token(api, &name, &password)?;
            Ok(json!({ "provider": "pia", "username": name, "password": password, "token": token, "token_fetched_at": now_secs(), "device_name": name }))
        }
        "cyberghost" => {
            let (name, password) = both("CyberGhost username and password are required")?;
            cyberghost(api, &name, &password)
        }
        "ipvanish" => {
            let (name, password) = both("IPVanish email and password are required")?;
            ipvanish(api, &name, &password)
        }
        "ovpn" => {
            let (name, password) = both("OVPN username and password are required")?;
            ovpn(api, &name, &password)
        }
        _ => Err(format!("Paste or drop one {} WireGuard .conf file to unlock all servers", provider.to_uppercase()).into()),
    }
}

/// Free the device's place on the account. One that is gone already counts as done.
pub(super) fn unregister(api: &Api, device: &Value) -> Answer<()> {
    let filled = |key: &str| text(&device[key]);
    match device["provider"].as_str().unwrap_or_default() {
        "mullvad" => {
            let (Some(id), Some(account)) = (filled("device_id"), filled("account_number")) else { return Ok(()) };
            let token = format!("Bearer {}", mullvad_token(api, &account)?);
            let reply = api.ask("DELETE", &format!("{MULLVAD}/accounts/v1/devices/{id}"), &[("Authorization", &token)], Body::Empty)?;
            if reply.ok() || reply.status == 404 { Ok(()) } else { Err(format!("Mullvad: {} (HTTP {})", words(&reply, &["error"]), reply.status).into()) }
        }
        "ivpn" => {
            let Some(token) = filled("session_token") else { return Ok(()) };
            let reply = api.ask("POST", &format!("{IVPN}/v4/session/delete"), &[], Body::Json(&json!({ "session_token": token })))?;
            if reply.ok() || matches!(reply.status, 401 | 404) { Ok(()) } else { Err(format!("IVPN: {} (HTTP {})", words(&reply, &["message"]), reply.status).into()) }
        }
        "cyberghost" => {
            let (Some(id), Some(name), Some(password)) = (filled("device_id"), filled("username"), filled("password")) else { return Ok(()) };
            let jwt = cyberghost_token(api, &name, &password)?;
            cyberghost_call(api, "DELETE", &format!("/my/devices/{id}"), Some(&jwt), None).map(drop)
        }
        "ovpn" => {
            let (Some(name), Some(password), Some(key)) = (filled("username"), filled("password"), filled("public_key")) else { return Ok(()) };
            ovpn_keys(api, "DELETE", &[("username", &name), ("password", &password), ("key", &key)]).map(drop)
        }
        _ => Ok(()), // one key for the whole account, or nothing to give back
    }
}

pub(super) fn routes(api: &Api, provider: &str, device: &mut Value) -> Answer<Vec<Value>> {
    if let Some(routes) = places::public(api, provider, device)? {
        return Ok(routes);
    }
    if provider == "ipvanish" {
        let token = ipvanish_token(api, device)?;
        return Ok(places::ipvanish(&ipvanish_call(api, "GET", "/servers?simple_type=true", "3.5", Some(&token), None)?));
    }
    cyberghost_routes(api, device)
}

fn mullvad_token(api: &Api, account: &str) -> Answer<String> {
    let number: String = account.chars().filter(char::is_ascii_digit).collect();
    if number.len() != 16 {
        return Err("a Mullvad account number is 16 digits".into());
    }
    let reply = api.ask("POST", &format!("{MULLVAD}/auth/v1/token"), &[], Body::Json(&json!({ "account_number": number })))?;
    if !reply.ok() {
        return Err(format!("Mullvad: {} (HTTP {})", words(&reply, &["error"]), reply.status).into());
    }
    Ok(text(&reply.json("Mullvad")?["access_token"]).ok_or("Mullvad did not return an access token")?)
}

fn mullvad(api: &Api, account: &str) -> Answer<Value> {
    let token = format!("Bearer {}", mullvad_token(api, account)?);
    let (private, public) = key_pair()?;
    let asked = json!({ "pubkey": public, "hijack_dns": false });
    let reply = api.ask("POST", &format!("{MULLVAD}/accounts/v1/devices"), &[("Authorization", &token)], Body::Json(&asked))?;
    if !reply.ok() {
        return Err(format!("Mullvad: {} (HTTP {})", words(&reply, &["error"]), reply.status).into());
    }
    let device = reply.json("Mullvad")?;
    let addresses: Vec<String> = ["ipv4_address", "ipv6_address"].iter().filter_map(|key| text(&device[*key])).collect();
    if addresses.is_empty() {
        return Err("Mullvad did not return an address for this device".into());
    }
    Ok(json!({
        "provider": "mullvad", "account_number": account.chars().filter(char::is_ascii_digit).collect::<String>(), "device_id": device["id"],
        "device_name": device["name"], "private_key": private, "addresses": addresses, "dns": ["10.64.0.1"], "mtu": 1380,
    }))
}

fn warp(api: &Api) -> Answer<Value> {
    const HEADERS: [(&str, &str); 2] = [("CF-Client-Version", "a-6.10-2158"), ("User-Agent", "okhttp/3.12.1")];
    let refused = |reply: &Reply| match reply.stopped_at_the_door() {
        true => NoCheck::Engine("cloudflare_turned_rust_away"),
        false => format!("Cloudflare WARP API error (HTTP {}): {}", reply.status, reply.start(240)).into(),
    };
    let (private, public) = key_pair()?;
    let asked = json!({ "key": public, "install_id": "", "fcm_token": "", "tos": utc_now(), "type": "Android", "locale": "en_US" });
    let reply = api.ask("POST", &format!("{WARP}/reg"), &HEADERS, Body::Json(&asked))?;
    if !reply.ok() {
        return Err(refused(&reply));
    }
    let told = reply.json("Cloudflare WARP")?;
    let (Some(id), Some(token)) = (text(&told["id"]), text(&told["token"])) else {
        return Err("Cloudflare WARP registration did not return device credentials".into());
    };
    let bearer = format!("Bearer {token}");
    // WARP is on by default for a new device; this only makes sure.
    let on = api.ask("PATCH", &format!("{WARP}/reg/{id}"), &[HEADERS[0], HEADERS[1], ("Authorization", &bearer)], Body::Json(&json!({ "warp_enabled": true })));
    if let Err(why) = on {
        eprintln!("[VPN_WARP] turning the new device on got no answer: {why}");
    }
    let config = &told["config"];
    let mut addresses = vec![with_mask(&text(&config["interface"]["addresses"]["v4"]).unwrap_or_else(|| "172.16.0.2".into()), 32)];
    addresses.extend(text(&config["interface"]["addresses"]["v6"]).map(|v6| with_mask(&v6, 128)));
    let peer = &config["peers"][0];
    let mut endpoint = text(&peer["endpoint"]["v4"]).or_else(|| text(&peer["endpoint"]["host"])).unwrap_or_else(|| WARP_ENDPOINT.into());
    if !endpoint.contains(':') {
        endpoint.push_str(":2408");
    }
    use base64::Engine as _;
    let reserved = text(&config["client_id"]).and_then(|id| base64::engine::general_purpose::STANDARD.decode(id).ok()).filter(|b| b.len() >= 3).map(|b| b[..3].to_vec());
    Ok(json!({
        "provider": "warp", "device_id": id, "device_name": "Cloudflare WARP (Free)", "token": token, "private_key": private, "addresses": addresses,
        "dns": ["1.1.1.1", "1.0.0.1"], "mtu": 1280, "reserved": reserved, "endpoint": endpoint,
        "peer_public_key": text(&peer["public_key"]).unwrap_or_else(|| WARP_KEY.into()),
    }))
}

/// Now as `2026-12-29T10:20:30.000Z`.
fn utc_now() -> String {
    let seconds = now_secs() as i64;
    let (days, rest) = (seconds.div_euclid(86_400), seconds.rem_euclid(86_400));
    // Howard Hinnant's days-to-date: years begin in March, so the leap day comes last.
    let z = days + 719_468;
    let (era, of_era) = (z.div_euclid(146_097), z.rem_euclid(146_097));
    let year = (of_era - of_era / 1_460 + of_era / 36_524 - of_era / 146_096) / 365;
    let day_of_year = of_era - (365 * year + year / 4 - year / 100);
    let shifted = (5 * day_of_year + 2) / 153;
    let (day, month) = (day_of_year - (153 * shifted + 2) / 5 + 1, if shifted < 10 { shifted + 3 } else { shifted - 9 });
    format!("{:04}-{month:02}-{day:02}T{:02}:{:02}:{:02}.000Z", year + era * 400 + i64::from(month <= 2), rest / 3600, rest / 60 % 60, rest % 60)
}

fn ivpn(api: &Api, account: &str, force: bool, code: Option<String>) -> Answer<Value> {
    let (private, public) = key_pair()?;
    let mut asked = json!({ "account_id": account, "wg_public_key": public, "force": force });
    if let Some(code) = code {
        asked["confirmation"] = json!(code);
    }
    let reply = api.ask("POST", &format!("{IVPN}/v4/session/new"), &[], Body::Json(&asked))?;
    if !reply.ok() {
        return Err(format!("IVPN: {} (HTTP {})", words(&reply, &["message"]), reply.status).into());
    }
    let told = reply.json("IVPN")?;
    if let Some(status) = told["status"].as_i64().filter(|status| !matches!(status, 0 | 200)) {
        return Err(text(&told["message"]).unwrap_or_else(|| format!("IVPN session error (status {status})")).into());
    }
    let (Some(token), Some(address)) = (text(&told["token"]), text(&told["wireguard"]["ip_address"])) else {
        return Err("IVPN did not return a WireGuard IP address or session token".into());
    };
    Ok(json!({
        "provider": "ivpn", "account_id": account, "session_token": token, "device_name": text(&told["device_name"]).unwrap_or_else(|| account.into()),
        "private_key": private, "addresses": [with_mask(&address, 32)], "dns": ["172.16.0.1"], "mtu": 1380,
    }))
}

fn nordvpn(api: &Api, token: &str) -> Answer<Value> {
    let auth = format!("Basic {}", base64(format!("token:{token}").as_bytes()));
    let reply = api.ask("GET", "https://api.nordvpn.com/v1/users/services/credentials", &[places::OWN_AGENT, ("Authorization", &auth)], Body::Empty)?;
    match reply.status {
        401 => return Err("NordVPN: Invalid or expired access token (HTTP 401)".into()),
        status if status >= 400 => return Err(format!("NordVPN: {} (HTTP {status})", reply.start(200)).into()),
        _ => {}
    }
    let key = text(&reply.json("NordVPN")?["nordlynx_private_key"]).ok_or("NordVPN credentials response did not include nordlynx_private_key")?;
    Ok(json!({
        "provider": "nordvpn", "access_token": token, "device_name": "NordLynx", "private_key": key, "addresses": ["10.5.0.2/16"],
        "dns": ["103.86.96.100", "103.86.99.100"], "mtu": 1380,
    }))
}

fn pia_token(api: &Api, name: &str, password: &str) -> Answer<String> {
    let url = "https://www.privateinternetaccess.com/api/client/v2/token";
    let reply = api.ask("POST", url, &[], Body::Form(&[("username", name), ("password", password)]))?;
    match reply.status {
        401 => Err("PIA: Invalid username or password (HTTP 401)".into()),
        status if status >= 400 => Err(format!("PIA token error (HTTP {status}): {}", reply.start(200)).into()),
        _ => Ok(text(&reply.json("PIA")?["token"]).ok_or("PIA did not return an authentication token")?),
    }
}

/// A token that still works, and whether the device changed for it.
pub(super) fn pia_fresh_token(api: &Api, device: &mut Value) -> Answer<(String, bool)> {
    let age = now_secs() - device["token_fetched_at"].as_f64().unwrap_or(0.0);
    if let Some(token) = text(&device["token"]).filter(|_| age <= PIA_TOKEN_LASTS) {
        return Ok((token, false));
    }
    let of = |key: &str| text(&device[key]).ok_or("PIA: sign in again");
    let token = pia_token(api, &of("username")?, &of("password")?)?;
    device["token"] = json!(token);
    device["token_fetched_at"] = json!(now_secs());
    Ok((token, true))
}

fn cyberghost_call(api: &Api, method: &str, path: &str, jwt: Option<&str>, body: Option<&Value>) -> Answer<Value> {
    // The key and agent of its Linux program.
    let agent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/69.0.3497.100 Safari/537.36";
    let bearer = jwt.map(|jwt| format!("Bearer {jwt}"));
    let mut headers = vec![("x-app-key", "QzgDsDNUXlgF9jehkTHHtBJwwI4RyInkZQDRJfLyz"), ("User-Agent", agent)];
    headers.extend(bearer.as_deref().map(|bearer| ("Authorization", bearer)));
    let reply = api.ask(method, &format!("{CYBERGHOST}{path}"), &headers, body.map_or(Body::Empty, Body::Json))?;
    if !reply.ok() {
        return Err(format!("CyberGhost: {} (HTTP {})", words(&reply, &["errorMessage", "message"]), reply.status).into());
    }
    Ok(reply.json("CyberGhost")?)
}

fn cyberghost_token(api: &Api, name: &str, password: &str) -> Answer<String> {
    let told = cyberghost_call(api, "POST", "/my/account/jwt?language=en", None, Some(&json!({ "userName": name, "password": password })))?;
    Ok(text(&told["jwt"]).ok_or("CyberGhost did not return a JWT token")?)
}

fn cyberghost(api: &Api, name: &str, password: &str) -> Answer<Value> {
    let jwt = cyberghost_token(api, name, password)?;
    let account = cyberghost_call(api, "GET", "/my/account?fields=(id,userName,location,activeProduct.plan)&language=en", Some(&jwt), None)?;
    let host = std::env::var("COMPUTERNAME").or_else(|_| std::fs::read_to_string("/etc/hostname")).unwrap_or_else(|_| "computer".into());
    let machine = format!("mossdl-{}", host.trim().chars().take(24).collect::<String>());
    let device = cyberghost_call(api, "POST", "/my/devices", Some(&jwt), Some(&json!({ "data": { "linuxApp": true, "machineName": machine } })))?;
    let (Some(token), Some(secret)) = (text(&device["token"]), text(&device["secret"]).or_else(|| text(&device["tokenSecret"]))) else {
        return Err("CyberGhost device registration did not return token/secret".into());
    };
    let at = |key: &str| account["location"][key].as_f64().unwrap_or(0.0);
    // Its long sign-in token is left out: it would not fit in the Windows keychain, and a new one is a question away.
    Ok(json!({
        "provider": "cyberghost", "username": name, "password": password, "device_id": device["id"],
        "device_name": text(&device["name"]).unwrap_or(machine), "token": token, "secret": secret, "user_id": account["id"],
        "plan_id": account["activeProduct"]["plan"]["id"], "lat": at("latitude"), "lon": at("longitude"),
    }))
}

fn cyberghost_routes(api: &Api, device: &Value) -> Answer<Vec<Value>> {
    let of = |key: &str| text(&device[key]).unwrap_or_default();
    let jwt = cyberghost_token(api, &of("username"), &of("password"))?;
    let ask = |filter: &str, more: &[(&str, &str)]| {
        let (user, lat, lon) = (of("user_id"), of("lat"), of("lon"));
        let query = url::form_urlencoded::Serializer::new(String::new()).append_pair("filter_protocol", "wireguard").extend_pairs(more)
            .append_pair("filter_user_id", &user).append_pair("filter_user_latitude", &lat).append_pair("filter_user_longitude", &lon).finish();
        cyberghost_call(api, "GET", &format!("/my/servers/filters/{filter}?{query}"), Some(&jwt), None)
    };
    let countries = ask("73", &[("filter_user_plans_id", &of("plan_id"))])?;
    let countries = [&countries, &countries["items"], &countries["countries"]].into_iter().find_map(|v| v.as_array().filter(|a| !a.is_empty())).cloned().unwrap_or_default();
    let mut routes = Vec::new();
    for country in countries.iter().take(40) {
        let Some(code) = ["countryCode", "code", "id"].iter().find_map(|key| text(&country[*key])).map(|code| code.to_uppercase()) else { continue };
        let name = text(&country["name"]).or_else(|| text(&country["displayName"])).unwrap_or_else(|| code.clone());
        match ask("74", &[("filter_country", &code)]) {
            Ok(servers) => routes.extend(places::cyberghost(&code, &name, &servers)),
            Err(NoCheck::Failed(why)) => eprintln!("[VPN_PLACES] CyberGhost did not list its servers in {code}: {why}"),
            Err(engine) => return Err(engine),
        }
    }
    Ok(places::sorted(routes))
}

pub(super) fn ipvanish_call(api: &Api, method: &str, path: &str, version: &str, token: Option<&str>, body: Option<Value>) -> Answer<Value> {
    let bearer = token.map(|token| format!("Bearer {token}"));
    let mut headers = vec![("X-API-Key", IPVANISH_KEY), ("X-API-Version", version), ("User-Agent", "IPVanish 4.3.33 (Windows)")];
    headers.extend(bearer.as_deref().map(|bearer| ("Authorization", bearer)));
    let body = body.map(|mut body| {
        body["api_key"] = json!(IPVANISH_KEY);
        body
    });
    let reply = api.ask(method, &format!("{IPVANISH}{path}"), &headers, body.as_ref().map_or(Body::Empty, Body::Json))?;
    match reply.status {
        _ if reply.stopped_at_the_door() => Err(NoCheck::Engine("cloudflare_turned_rust_away")),
        401 => Err("IPVanish: Invalid email or password (HTTP 401)".into()),
        status if status >= 400 => Err(format!("IPVanish API error (HTTP {status}): {}", reply.start(220)).into()),
        _ => Ok(reply.json("IPVanish")?),
    }
}

fn ipvanish(api: &Api, name: &str, password: &str) -> Answer<Value> {
    let asked = json!({ "client": "IPVanish 4.3.33", "os": "Windows", "username": name, "password": password });
    let told = ipvanish_call(api, "POST", "/login", "3.4", None, Some(asked))?;
    let token = text(&told["access_token"]).ok_or("IPVanish login did not return an access_token")?;
    let email = text(&told["email"]).unwrap_or_else(|| name.into());
    Ok(json!({
        "provider": "ipvanish", "email": email, "device_name": email, "access_token": token, "refresh_token": told["refresh_token"],
        "access_expire_epoch": told["access_expire_epoch"].as_f64().unwrap_or(now_secs() + 3600.0), "client_uuid": new_uuid_v4()?,
    }))
}

/// A token that still works. The device changes when a new one had to be asked for.
pub(super) fn ipvanish_token(api: &Api, device: &mut Value) -> Answer<String> {
    let token = text(&device["access_token"]);
    let left = device["access_expire_epoch"].as_f64().unwrap_or(0.0) - now_secs();
    let refresh = text(&device["refresh_token"]);
    if let (Some(token), true) = (&token, left > 120.0 || refresh.is_none()) {
        return Ok(token.clone());
    }
    let refresh = refresh.ok_or("IPVanish: sign in again")?;
    let asked = json!({ "client": "IPVanish 4.3.33", "os": "Windows", "refresh_token": refresh });
    let told = ipvanish_call(api, "POST", "/login", "3.4", None, Some(asked))?;
    if let Some(new) = text(&told["access_token"]) {
        device["access_token"] = json!(new);
        device["refresh_token"] = json!(text(&told["refresh_token"]).unwrap_or(refresh));
        device["access_expire_epoch"] = json!(told["access_expire_epoch"].as_f64().unwrap_or(now_secs() + 3600.0));
        return Ok(new);
    }
    Ok(token.ok_or("IPVanish: sign in again")?)
}

fn ovpn_keys(api: &Api, method: &str, fields: &[(&str, &str)]) -> Answer<Value> {
    let reply = api.ask(method, OVPN, &[places::OWN_AGENT], Body::Form(fields))?;
    match reply.status {
        401 | 403 => Err("OVPN: Invalid username or password".into()),
        423 => Err("OVPN: Key changes are temporarily rate-limited; try again in a minute".into()),
        404 if method == "DELETE" => Ok(json!({})),
        status if status >= 400 => {
            let told: Value = serde_json::from_str(&reply.text).unwrap_or_default();
            let all: Vec<String> = told["errors"].as_object().into_iter().flat_map(|errors| errors.values())
                .flat_map(|v| v.as_array().cloned().unwrap_or_else(|| vec![v.clone()])).filter_map(|v| text(&v)).collect();
            let why = text(&told["error"]["message"]).or_else(|| Some(all.join("; ")).filter(|t| !t.is_empty())).unwrap_or_else(|| reply.start(240));
            Err(format!("OVPN: {why} (HTTP {status})").into())
        }
        _ => Ok(reply.json("OVPN")?),
    }
}

fn ovpn(api: &Api, name: &str, password: &str) -> Answer<Value> {
    let (private, public) = key_pair()?;
    let told = ovpn_keys(api, "POST", &[("username", name), ("password", password), ("new_key", &public)])?;
    let data = if told["data"].is_object() { &told["data"] } else { &told };
    let mut addresses = vec![with_mask(&text(&data["ipv4"]).ok_or("OVPN did not return an IPv4 tunnel address")?, 32)];
    addresses.extend(text(&data["ipv6"]).map(|v6| with_mask(&v6, 128)));
    Ok(json!({
        "provider": "ovpn", "username": name, "password": password, "key_id": data["id"], "public_key": public, "device_name": name,
        "private_key": private, "addresses": addresses, "dns": ["46.227.67.134", "192.165.9.158"], "mtu": 1320,
    }))
}

/// One file of a provider holds the key that works on all its servers.
fn from_conf(provider: &str, conf: &str) -> Result<Value, String> {
    let parsed = wireguard_conf::parse(conf)?;
    let (interface, peer) = (&parsed["interface"], &parsed["peer"]);
    let (dns, mtu): (&[&str], u32) = match provider {
        "airvpn" => (&["10.128.0.1"], 1320),
        "surfshark" => (&["162.252.172.57"], 1380),
        "ovpn" => (&["46.227.67.134", "192.165.9.158"], 1320),
        _ => (&["10.255.255.3"], 1380),
    };
    let named = wireguard_conf::split(&interface["DNS"]);
    let mut device = json!({
        "provider": provider, "device_name": format!("{} (Seeded Key)", provider.to_uppercase()), "private_key": interface["PrivateKey"],
        "addresses": wireguard_conf::split(&interface["Address"]), "dns": if named.is_empty() { dns.to_vec() } else { named },
        "mtu": interface["MTU"].as_str().and_then(|m| m.parse::<u32>().ok()).unwrap_or(mtu),
    });
    match text(&peer["PresharedKey"]) {
        Some(key) => device["preshared_key"] = json!(key),
        None if matches!(provider, "airvpn" | "windscribe") => {
            return Err(format!("{} WireGuard configs require a PresharedKey in [Peer].", provider.to_uppercase()));
        }
        None => {}
    }
    Ok(device)
}

#[cfg(test)]
mod tests {
    #[test]
    fn the_date_has_the_form_cloudflare_asks_for() {
        let now = super::utc_now();
        assert!(now.len() == 24 && now.ends_with(".000Z") && now.starts_with("20"), "{now}");
    }
}

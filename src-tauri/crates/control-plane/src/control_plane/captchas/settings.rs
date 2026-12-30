//! What the Solvers tab shows and saves. Keys are in the keychain; the database has the rest, as `engine/captcha.py`
//! writes it. Audio, FlareSolverr and 2Captcha also have a switch in Settings, and that one counts.

use crate::archive::ranges::{Way, Web};
use crate::control_plane::keychain::Keychain;
use crate::control_plane::store::RustTaskStore;
use crate::control_plane::vpn::api::{number, place, Api, Body};
use serde_json::{json, Map, Value};
use std::net::{TcpStream, ToSocketAddrs};
use std::time::Duration;

/// In the order of `_register_default_solvers`: id, name, priority. Those without a key work from the start.
const SOLVERS: [(&str, &str, i64); 11] = [
    ("local_ocr", "Local OCR & Heuristics", 10),
    ("darknet_yolo", "Darknet YOLOv4-Tiny (Offline)", 15),
    ("ddddocr", "ddddocr Offline Neural OCR", 25),
    ("audio_speech", "Buster Audio Speech Recognizer (hCaptcha / reCAPTCHA)", 40),
    ("flaresolverr", "FlareSolverr Anti-Bot & Turnstile Bypass", 40),
    ("automated_browser", "Automated Headless Browser (Clearcote / Camoufox)", 35),
    ("twocaptcha", "Cloud API (twocaptcha)", 50),
    ("anticaptcha", "Cloud API (anticaptcha)", 50),
    ("capmonster", "Cloud API (capmonster)", 50),
    ("browser_loopback", "Browser Loopback Bridge (Turnstile / hCaptcha / reCAPTCHA)", 70),
    ("interactive_ui", "Interactive Desktop UI", 100),
];
/// The public key that the Buster extension uses for Wit.ai.
const WIT: &str = "774K24C6OISZ74X3F4XW6X4Y5K26K35B";
const FLARESOLVERR: &str = "http://127.0.0.1:8191";

/// The name of a solver's key in the keychain.
fn key_name(solver: &str) -> Option<&'static str> {
    Some(match solver {
        "twocaptcha" => "captcha-2captcha",
        "anticaptcha" => "captcha-anticaptcha",
        "capmonster" => "captcha-capmonster",
        "audio-wit" => "captcha-audio-wit",
        "audio-google" => "captcha-audio-google",
        _ => return None,
    })
}

fn paid(solver: &str) -> bool {
    matches!(solver, "twocaptcha" | "anticaptcha" | "capmonster")
}

/// The switch in Settings for this solver.
fn switch(solver: &str) -> Option<&'static str> {
    match solver {
        "audio_speech" => Some("captchaAudio"),
        "flaresolverr" => Some("captchaFlare"),
        "twocaptcha" => Some("captcha2captcha"),
        _ => None,
    }
}

fn key(keys: &Keychain, solver: &str) -> Result<String, String> {
    let name = key_name(solver).ok_or_else(|| format!("{solver} has no key"))?;
    Ok(keys.get(name)?.unwrap_or_default())
}

fn masked(key: &str) -> String {
    let letters: Vec<char> = key.chars().collect();
    match letters.len() {
        0 => String::new(),
        1..=8 => "***".into(),
        n => format!("{}...{}", letters[..4].iter().collect::<String>(), letters[n - 4..].iter().collect::<String>()),
    }
}

pub(super) fn config(store: &RustTaskStore, keys: &Keychain) -> Result<Value, String> {
    let saved = store.get_setting("captcha_config")?.unwrap_or_default();
    let ui = store.get_settings()?["captcha"].take();
    let mut solvers = Vec::new();
    for (id, name, priority) in SOLVERS {
        let item = saved["solvers"].as_array().into_iter().flatten().find(|item| item["id"] == id).unwrap_or(&Value::Null);
        let enabled = switch(id).and_then(|switch| ui[switch].as_bool()).or_else(|| item["enabled"].as_bool()).unwrap_or(!paid(id));
        let mut shown = json!({ "id": id, "name": name, "priority": item["priority"].as_i64().unwrap_or(priority), "enabled": enabled });
        let secret = if paid(id) {
            Some(key(keys, id)?)
        } else if id == "audio_speech" {
            let service = item["speech_service"].as_str().filter(|s| !s.is_empty()).unwrap_or("wit");
            shown["speech_service"] = json!(service);
            let own = key(keys, if service == "wit" { "audio-wit" } else { "audio-google" })?;
            Some(if own.is_empty() && service == "wit" { WIT.to_owned() } else { own })
        } else {
            None
        };
        if let Some(secret) = secret {
            (shown["has_key"], shown["masked_key"]) = (json!(!secret.is_empty()), json!(masked(&secret)));
        }
        solvers.push(shown);
    }
    solvers.sort_by_key(|solver| solver["priority"].as_i64());
    let on = |name: &str, otherwise: bool| ui[name].as_bool().unwrap_or(otherwise);
    Ok(json!({
        "solvers": solvers, "sound_enabled": on("captchaSound", false), "auto_skip_timeout": on("captchaAutoSkip", true),
        "auto_open_browser": on("captchaAutoOpenManual", false),
    }))
}

pub(super) fn set_config(store: &RustTaskStore, keys: &Keychain, change: &Value) -> Result<Value, String> {
    let mut saved = config(store, keys)?;
    let mut switches = Map::new();
    for wanted in change["solvers"].as_array().into_iter().flatten() {
        let Some(id) = wanted["id"].as_str() else { continue };
        let Some(solver) = saved["solvers"].as_array_mut().into_iter().flatten().find(|solver| solver["id"] == id) else { continue };
        if let Some(priority) = wanted["priority"].as_i64() {
            solver["priority"] = json!(priority);
        }
        if let (Some(service), "audio_speech") = (wanted["speech_service"].as_str(), id) {
            solver["speech_service"] = json!(service);
        }
        let mut enabled = wanted["enabled"].as_bool();
        if let Some(new) = wanted["api_key"].as_str().map(str::trim).filter(|new| !new.is_empty()) {
            let of = match solver["speech_service"].as_str() {
                Some("wit") => "audio-wit",
                Some(_) => "audio-google",
                None => id,
            };
            if let Some(name) = key_name(of) {
                keys.set(name, new)?;
                enabled = if paid(id) { Some(true) } else { enabled };
            }
        }
        if let Some(enabled) = enabled {
            solver["enabled"] = json!(enabled);
            if let Some(switch) = switch(id) {
                switches.insert(switch.into(), json!(enabled));
            }
        }
    }
    for (name, switch) in [("sound_enabled", "captchaSound"), ("auto_skip_timeout", "captchaAutoSkip"), ("auto_open_browser", "captchaAutoOpenManual")] {
        if let Some(on) = change[name].as_bool() {
            switches.insert(switch.into(), json!(on));
        }
    }
    if !switches.is_empty() {
        store.update_settings(&json!({ "captcha": switches }))?;
    }
    store.set_setting("captcha_config", &saved)?;
    let now = config(store, keys)?;
    store.set_setting("captcha_config", &now)?; // The engine reads the same when it starts.
    Ok(now)
}

/// What is left on the account of a paid solver.
pub(super) fn balance(way: Way, keys: &Keychain, solver: &str) -> Result<Value, String> {
    if !paid(solver) {
        return Err(format!("{solver} has no balance to check"));
    }
    let key = key(keys, solver)?;
    if key.is_empty() {
        return Err("no API key saved".into());
    }
    let web = Web::new(way)?;
    let site = match solver {
        "twocaptcha" => {
            let query = url::form_urlencoded::Serializer::new(String::new()).append_pair("key", &key).finish();
            let reply = Api(&web).ask("GET", &format!("https://2captcha.com/res.php?{query}&action=getbalance&json=1"), &[], Body::Empty);
            let told = reply.and_then(|reply| reply.json(solver)).map_err(|why| why.replace(&key, "***"))?;
            return if told["status"] == 1 {
                Ok(json!({ "solver_id": solver, "balance": number(&told["request"], 0.0) }))
            } else {
                Err(told["request"].as_str().unwrap_or("the service gave no balance").replace(&key, "***"))
            };
        }
        "anticaptcha" => "https://api.anti-captcha.com",
        _ => "https://api.capmonster.cloud",
    };
    let reply = Api(&web).ask("POST", &format!("{site}/getBalance"), &[], Body::Json(&json!({ "clientKey": key })))?;
    let told = reply.json(solver)?;
    match told["balance"].as_f64() {
        Some(balance) if told["errorId"].as_i64().unwrap_or(0) == 0 => Ok(json!({ "solver_id": solver, "balance": balance })),
        _ => Err(told["errorCode"].as_str().unwrap_or("the service gave no balance").replace(&key, "***")),
    }
}

fn endpoint(store: &RustTaskStore) -> Result<String, String> {
    Ok(store.get_setting("flaresolverr_endpoint")?.and_then(|e| e.as_str().map(String::from)).unwrap_or_else(|| FLARESOLVERR.into()))
}

/// Whether something answers there. It runs on this computer or in the home network, so no route is used.
fn reachable(endpoint: &str) -> bool {
    let Ok(url) = url::Url::parse(endpoint) else { return false };
    let place = (url.host_str().unwrap_or("127.0.0.1").trim_matches(['[', ']']).to_owned(), url.port_or_known_default().unwrap_or(80));
    place.to_socket_addrs().is_ok_and(|mut found| found.any(|address| TcpStream::connect_timeout(&address, Duration::from_secs(1)).is_ok()))
}

pub(super) fn flaresolverr_health(store: &RustTaskStore) -> Result<Value, String> {
    let endpoint = endpoint(store)?;
    let available = reachable(&endpoint);
    let health = available.then(|| {
        let web = Web::new(Way { proxy: None, open: std::sync::Arc::new(|| true) }).ok()?;
        let (status, told, _) = web.ask_long(|client| client.get(place(&format!("{endpoint}/health"))), Duration::from_secs(2), 1 << 20).ok()?;
        serde_json::from_slice::<Value>(&told).ok().filter(|_| status < 400)
    });
    Ok(json!({ "available": available, "endpoint": endpoint, "health": health.flatten() }))
}

pub(super) fn flaresolverr_configure(store: &RustTaskStore, new: Option<&str>) -> Result<Value, String> {
    if let Some(new) = new {
        store.set_setting("flaresolverr_endpoint", &json!(new.trim_end_matches('/')))?;
    }
    let endpoint = endpoint(store)?;
    Ok(json!({ "configured": true, "available": reachable(&endpoint), "endpoint": endpoint }))
}

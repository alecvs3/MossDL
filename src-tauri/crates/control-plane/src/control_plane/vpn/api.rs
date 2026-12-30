//! Requests to a VPN provider's own site. Passwords and tokens are in them, so neither they nor addresses are logged.

use crate::archive::ranges::Web;
use base64::Engine as _;
use serde_json::Value;
use std::time::Duration;

/// NordVPN's list of servers is the longest, about 25 MB unpacked.
const MOST: usize = 64 << 20;

pub(in crate::control_plane) enum Body<'a> {
    Empty,
    Json(&'a Value),
    Form(&'a [(&'a str, &'a str)]),
}

pub(in crate::control_plane) struct Api<'a>(pub &'a Web);

pub(in crate::control_plane) struct Reply {
    pub status: u16,
    pub text: String,
}

impl Reply {
    pub fn ok(&self) -> bool {
        self.status < 400
    }

    /// Python reads an empty answer as an empty object.
    pub fn json(&self, who: &str) -> Result<Value, String> {
        if self.text.trim().is_empty() {
            return Ok(serde_json::json!({}));
        }
        serde_json::from_str(&self.text).map_err(|_| format!("{who}: the answer cannot be read"))
    }

    /// The start of what the site said, for a message.
    pub fn start(&self, letters: usize) -> String {
        self.text.chars().take(letters).collect()
    }

    /// Cloudflare turned the request away before the provider saw it. The engine's client looks like a browser.
    pub fn stopped_at_the_door(&self) -> bool {
        matches!(self.status, 403 | 503) && self.text.trim_start().starts_with('<')
    }
}

#[cfg(test)]
thread_local! {
    /// Stands in for every provider: `https://host/path` is asked as `<this>/host/path`.
    pub(in crate::control_plane) static STAND_IN: std::cell::RefCell<Option<String>> = const { std::cell::RefCell::new(None) };
}

/// No test reaches a real site. What is not `https` is a server of the test already.
#[cfg(test)]
pub(in crate::control_plane) fn place(url: &str) -> String {
    // Asked for by hand: installs the real browsers.
    if std::env::var_os("MOSSDL_LIVE_INSTALLS").is_some() || !url.starts_with("https://") {
        return url.to_owned();
    }
    let base = STAND_IN.with_borrow(Clone::clone).or_else(|| std::env::var("MOSSDL_TEST_VPN_API").ok()).unwrap_or_else(|| "http://127.0.0.1:9".into());
    format!("{base}/{}", url.trim_start_matches("https://"))
}

#[cfg(not(test))]
pub(in crate::control_plane) fn place(url: &str) -> String {
    url.to_owned()
}

impl Api<'_> {
    pub fn ask(&self, method: &str, url: &str, headers: &[(&str, &str)], body: Body) -> Result<Reply, String> {
        let method = reqwest::Method::from_bytes(method.as_bytes()).map_err(|e| e.to_string())?;
        let (status, bytes, packed) = self.0.ask_long(|client| {
            let mut request = client.request(method, place(url)).header("Accept", "application/json");
            for (name, value) in headers {
                request = request.header(*name, *value);
            }
            match body {
                Body::Empty => request,
                Body::Json(value) => request.header("Content-Type", "application/json").body(value.to_string()),
                Body::Form(fields) => {
                    let text = url::form_urlencoded::Serializer::new(String::new()).extend_pairs(fields).finish();
                    request.header("Content-Type", "application/x-www-form-urlencoded").body(text)
                }
            }
        }, Duration::from_secs(25), MOST)?;
        let bytes = if packed { unpack(&bytes)? } else { bytes };
        Ok(Reply { status, text: String::from_utf8_lossy(&bytes).into_owned() })
    }

    pub fn get(&self, who: &str, url: &str, headers: &[(&str, &str)]) -> Result<Value, String> {
        let reply = self.ask("GET", url, headers, Body::Empty)?;
        if reply.ok() { reply.json(who) } else { Err(format!("{who}: {} (HTTP {})", reply.start(200), reply.status)) }
    }
}

fn unpack(bytes: &[u8]) -> Result<Vec<u8>, String> {
    use std::io::Read;
    let mut out = Vec::new();
    flate2::read::GzDecoder::new(bytes).take(MOST as u64).read_to_end(&mut out).map_err(|_| "the answer cannot be unpacked")?;
    Ok(out)
}

/// A fresh WireGuard key pair, private and public, in base64.
pub(in crate::control_plane) fn key_pair() -> Result<(String, String), String> {
    let mut private = [0u8; 32];
    getrandom::fill(&mut private).map_err(|e| format!("rng failed: {e}"))?;
    Ok((base64(&private), base64(&x25519_dalek::x25519(private, x25519_dalek::X25519_BASEPOINT_BYTES))))
}

pub(in crate::control_plane) fn base64(bytes: &[u8]) -> String {
    base64::engine::general_purpose::STANDARD.encode(bytes)
}

/// Text or a number as text; nothing for null and "".
pub(in crate::control_plane) fn text(value: &Value) -> Option<String> {
    match value {
        Value::String(text) => Some(text.trim().to_owned()).filter(|t| !t.is_empty()),
        Value::Number(number) => Some(number.to_string()),
        _ => None,
    }
}

/// A number, also written as text. Python takes 0 for "not told", and so does this.
pub(in crate::control_plane) fn number(value: &Value, otherwise: f64) -> f64 {
    value.as_f64().or_else(|| value.as_str()?.trim().parse().ok()).filter(|n| *n != 0.0).unwrap_or(otherwise)
}

/// An address with the length of its network.
pub(in crate::control_plane) fn with_mask(address: &str, bits: u8) -> String {
    let address = address.trim();
    if address.contains('/') { address.to_owned() } else { format!("{address}/{bits}") }
}

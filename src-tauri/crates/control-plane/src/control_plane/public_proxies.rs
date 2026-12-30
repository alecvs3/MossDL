//! The list of free proxies, and trying one out with a real request.

use super::dev_log::DevLogSink;
use super::route_rpc::{through, with_sign_in};
use crate::archive::ranges::{NoAnswer, Way, Web};
use serde_json::{json, Value};
use std::error::Error;
use std::io::ErrorKind;
use std::sync::Mutex;
use std::time::{Duration, Instant};

const KEEP: Duration = Duration::from_secs(60);
const ECHO: &str = "http://httpbin.org/ip";

/// The last list, shown again for a minute and when the site does not answer.
#[derive(Default)]
pub(super) struct List(Mutex<Option<(Instant, Vec<Value>)>>);

impl List {
    pub fn get(&self, way: Result<Way, String>, params: &Value, log: &DevLogSink) -> Value {
        let mut last = self.0.lock().unwrap_or_else(|p| p.into_inner());
        if !last.as_ref().is_some_and(|(at, list)| at.elapsed() < KEEP && !list.is_empty()) {
            match way.and_then(|way| fetch(way, params["limit"].as_i64().filter(|n| *n != 0).unwrap_or(50).clamp(10, 100))) {
                Ok(list) => *last = Some((Instant::now(), list)),
                Err(why) => {
                    log.record("WARN", "control_plane", "cp:routes", "[PUBLIC_PROXIES] The list could not be loaded; the last one is shown",
                        None, None, None, Some(json!({ "reason": why })), None);
                }
            }
        }
        let list = last.as_ref().map(|(_, list)| list.as_slice()).unwrap_or_default();
        let wanted = params["protocol"].as_str().filter(|p| !p.is_empty()).map(str::to_lowercase);
        let fits = |proxy: &&Value| wanted.as_ref().is_none_or(|wanted| {
            proxy["protocols"].as_array().into_iter().flatten().any(|p| p.as_str().is_some_and(|p| p.to_lowercase() == *wanted))
        });
        list.iter().filter(fits).cloned().collect()
    }
}

fn fetch(way: Way, count: i64) -> Result<Vec<Value>, String> {
    let url = format!("https://proxylist.geonode.com/api/proxy-list?page=1&limit={count}&sort_by=responseTime&sort_type=asc");
    let (status, body) = Web::new(way)?.ask(|client| client.get(url).header("User-Agent", "Transfer-Manager/0.1.0"), Duration::from_secs(8))?;
    if status >= 400 {
        return Err(format!("HTTP {status}"));
    }
    read(&body)
}

fn read(body: &[u8]) -> Result<Vec<Value>, String> {
    let answer: Value = serde_json::from_slice(body).map_err(|_| "the answer is not JSON")?;
    let text = |v: &Value| match v {
        Value::Null => String::new(),
        Value::String(s) => s.clone(),
        other => other.to_string(),
    };
    let number = |v: &Value| v.as_f64().or_else(|| v.as_str().and_then(|s| s.trim().parse().ok())).unwrap_or(0.0);
    Ok(answer["data"].as_array().into_iter().flatten().map(|item| {
        let speed = Some(number(&item["responseTime"])).filter(|n| *n != 0.0).unwrap_or_else(|| number(&item["latency"]));
        json!({
            "ip": text(&item["ip"]), "port": text(&item["port"]),
            "protocols": item["protocols"].as_array().cloned().unwrap_or_default(),
            "country": text(&item["country"]), "city": text(&item["city"]), "responseTime": speed as i64,
            "anonymityLevel": Some(text(&item["anonymityLevel"])).filter(|s| !s.is_empty()).unwrap_or_else(|| "elite".into()),
            "upTime": (number(&item["upTime"]) * 10.0).round() / 10.0,
        })
    }).collect())
}

/// A small download through the proxy.
pub(super) fn try_out(endpoint: &str, kind: &str, secret: Option<&str>) -> Value {
    let started = Instant::now();
    let signed_in = with_sign_in(endpoint, secret);
    let endpoint = signed_in.trim();
    let endpoint = match (endpoint.contains("://"), kind) {
        (true, _) => endpoint.to_owned(),
        (false, "http_proxy") => format!("http://{endpoint}"),
        (false, _) => format!("socks5://{endpoint}"),
    };
    let answer = through(kind, &endpoint).and_then(Web::new)
        .and_then(|web| web.try_ask(|client| client.get(ECHO), Duration::from_secs(6)).map_err(|why| problem(&why)));
    let took = started.elapsed().as_millis() as u64;
    let seen = answer.and_then(|(status, body)| match status {
        407 => Err("The proxy asks for a user name and password".into()),
        400.. => Err(format!("The proxy answered HTTP {status}")),
        _ => {
            let whole = String::from_utf8_lossy(&body);
            let origin = if whole.trim_start().starts_with('{') {
                let told: Value = serde_json::from_str(&whole).map_err(|_| "The proxy's answer cannot be read".to_owned())?;
                told["origin"].as_str().filter(|o| !o.is_empty()).map(String::from)
            } else {
                None
            };
            Ok((status, body.len(), origin.unwrap_or_else(|| whole.trim().chars().take(64).collect())))
        }
    });
    match seen {
        Ok((status, bytes, ip)) => json!({ "ok": true, "latency_ms": took, "egress_ip": ip, "status_code": status, "bytes_received": bytes }),
        Err(why) => json!({ "ok": false, "latency_ms": took, "error": why }),
    }
}

/// Why there was no answer, in words for the list of proxies.
fn problem(why: &NoAnswer) -> String {
    let error = match why {
        NoAnswer::VpnOff => return "the VPN is off".into(),
        NoAnswer::TooLong => return "the answer is too long".into(),
        NoAnswer::Net(error) => error,
    };
    if error.is_timeout() {
        return "No answer in time".into();
    }
    let (mut next, mut last): (Option<&dyn Error>, String) = (Some(error), error.to_string());
    while let Some(cause) = next {
        last = cause.to_string();
        if last.contains("dns error") {
            return "The proxy's address was not found".into();
        }
        match cause.downcast_ref::<std::io::Error>().map(std::io::Error::kind) {
            Some(ErrorKind::ConnectionRefused) => return "Nothing answers at this address".into(),
            Some(ErrorKind::TimedOut) => return "No answer in time".into(),
            Some(ErrorKind::ConnectionReset | ErrorKind::ConnectionAborted | ErrorKind::BrokenPipe | ErrorKind::UnexpectedEof) => {
                return "The proxy closed the connection".into();
            }
            _ => {}
        }
        if last.contains("connection closed before") {
            return "The proxy closed the connection".into();
        }
        if last.contains("failed to create underlying connection") {
            return "Nothing answers at this address".into(); // how a SOCKS proxy that is not there shows
        }
        next = cause.source();
    }
    last
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_list_with_gaps_is_read() {
        let body = br#"{"data":[{"ip":"1.2.3.4","port":"80","protocols":["http","SOCKS5"],"country":"NL","city":null,"responseTime":0,
            "latency":12.7,"upTime":98.76},{"ip":"::1","port":1080}]}"#;
        let list = read(body).unwrap();
        assert_eq!(list[0], json!({ "ip": "1.2.3.4", "port": "80", "protocols": ["http", "SOCKS5"], "country": "NL", "city": "",
            "responseTime": 12, "anonymityLevel": "elite", "upTime": 98.8 }));
        assert_eq!((&list[1]["port"], &list[1]["protocols"]), (&json!("1080"), &json!([])));
        assert!(read(b"<html>").is_err());
        let kept = List(Mutex::new(Some((Instant::now(), list))));
        let log = DevLogSink::new(&std::env::temp_dir().join(format!("mossdl_proxies_{}", std::process::id())));
        let socks = kept.get(Err("not asked".into()), &json!({ "protocol": "socks5" }), &log);
        assert_eq!(socks.as_array().unwrap().len(), 1);
    }
}

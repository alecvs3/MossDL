//! Reads pasted proxy lists: host:port, host:port:user:pass, user:pass@host:port, scheme://… and
//! JSON. Same rules as `src/figma/pages/routes/proxyParse.ts`; whatever the engine cannot route is
//! listed with the reason.

use std::collections::HashSet;

use serde_json::Value;

use crate::i18n::{fill, t};

#[derive(Clone, Debug, PartialEq)]
pub struct Proxy {
    pub socks: bool,
    pub host: String,
    pub port: u16,
    pub login: Option<(String, String)>,
}

impl Proxy {
    pub fn kind(&self) -> &'static str {
        if self.socks { "socks5" } else { "http_proxy" }
    }

    pub fn endpoint(&self) -> String {
        format!("{}://{}:{}", if self.socks { "socks5" } else { "http" }, self.host, self.port)
    }

    pub fn route_id(&self) -> String {
        let host: String = self.host.chars().map(|c| if c.is_ascii_alphanumeric() { c } else { '-' }).collect();
        format!("px-{}-{host}-{}", if self.socks { "s5" } else { "http" }, self.port)
    }
}

#[derive(Default, Debug)]
pub struct Parsed {
    pub proxies: Vec<Proxy>,
    /// The line and why it was skipped.
    pub rejected: Vec<(String, String)>,
}

fn parse_line(line: &str, socks_default: bool) -> Result<Proxy, String> {
    let mut rest = line.trim();
    let mut socks = socks_default;
    if let Some((scheme, after)) = rest.split_once("://") {
        socks = match scheme.to_lowercase().as_str() {
            "http" | "https" => false,
            "socks5" | "socks5h" | "socks" => true,
            "socks4" | "socks4a" => return Err(t("native.pxSocks4").into()),
            _ => return Err(fill("native.pxUnknownType", &[("scheme", scheme)])),
        };
        rest = after.strip_suffix('/').unwrap_or(after);
    }
    let mut login = None;
    if let Some((auth, after)) = rest.rsplit_once('@').filter(|(auth, _)| !auth.is_empty()) {
        let (user, pass) = auth.split_once(':').ok_or(t("native.pxLogin"))?;
        login = Some((user.to_string(), pass.to_string()));
        rest = after;
    }
    // An IPv6 address must be in brackets.
    let host_end = if rest.starts_with('[') { rest.find(']').map(|at| at + 1) } else { rest.find(':') };
    let (host, tail) = rest.split_at(host_end.ok_or(t("native.pxHostPort"))?);
    let mut parts = tail.strip_prefix(':').ok_or(t("native.pxHostPort"))?.splitn(3, ':');
    let port_text = parts.next().unwrap_or_default();
    if host.is_empty() || port_text.is_empty() || !port_text.bytes().all(|b| b.is_ascii_digit()) {
        return Err(t("native.pxHostPort").into());
    }
    let port = port_text.parse::<u16>().ok().filter(|p| *p > 0).ok_or_else(|| fill("native.pxPort", &[("port", port_text)]))?;
    match (parts.next(), parts.next()) {
        (None, _) => {}
        (Some(user), Some(pass)) if !user.is_empty() && !pass.is_empty() && !pass.contains(char::is_whitespace) => {
            login = Some((user.into(), pass.into()));
        }
        _ => return Err(t("native.pxHostPort").into()),
    }
    let plain = host.trim_start_matches('[').trim_end_matches(']');
    let valid = |c: char| c.is_ascii_alphanumeric() || c == '.' || if host.starts_with('[') { c == ':' } else { c == '-' };
    if plain.is_empty() || !plain.chars().all(valid) {
        return Err(fill("native.pxHost", &[("host", host)]));
    }
    Ok(Proxy { socks, host: host.into(), port, login })
}

/// A JSON entry as the text form, so both go through the same checks.
fn json_line(item: &Value) -> Option<String> {
    if let Some(line) = item.as_str() {
        return Some(line.into());
    }
    let object = item.as_object()?;
    let field = |names: &[&str]| {
        names.iter().find_map(|name| match object.get(*name)? {
            Value::String(s) => Some(s.clone()),
            Value::Number(n) => Some(n.to_string()),
            Value::Array(list) => list.first()?.as_str().map(str::to_string),
            _ => None,
        })
    };
    let scheme = field(&["type", "protocol", "scheme", "protocols"]).map(|s| format!("{s}://")).unwrap_or_default();
    let login = field(&["username"]).map(|user| format!("{user}:{}@", field(&["password"]).unwrap_or_default()));
    let host = field(&["host", "ip", "address"]).unwrap_or_default();
    Some(format!("{scheme}{}{host}:{}", login.unwrap_or_default(), field(&["port"]).unwrap_or_default()))
}

pub fn parse_proxies(text: &str, socks_default: bool) -> Parsed {
    let text = text.trim();
    let mut parsed = Parsed::default();
    let mut lines = Vec::new();
    if text.starts_with(['[', '{']) {
        match serde_json::from_str::<Value>(text) {
            Ok(Value::Array(items)) => {
                for item in &items {
                    match json_line(item) {
                        Some(line) => lines.push(line),
                        None => parsed.rejected.push((item.to_string(), t("native.pxNotProxy").into())),
                    }
                }
            }
            Ok(item) => lines.extend(json_line(&item)),
            // A bracketed IPv6 line also starts with "[".
            Err(_) if text.contains("]:") => lines.extend(text.lines().map(str::to_string)),
            Err(_) => {
                parsed.rejected.push((text.chars().take(60).collect(), t("native.pxBadJson").into()));
            }
        }
    } else {
        lines.extend(text.lines().map(str::to_string));
    }
    let mut seen = HashSet::new();
    for line in lines.iter().map(|l| l.trim()).filter(|l| !l.is_empty() && !l.starts_with('#')) {
        match parse_line(line, socks_default) {
            Ok(proxy) if seen.insert(proxy.route_id()) => parsed.proxies.push(proxy),
            Ok(_) => parsed.rejected.push((line.into(), t("native.pxDuplicate").into())),
            Err(reason) => parsed.rejected.push((line.into(), reason)),
        }
    }
    parsed
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn every_format_people_paste() {
        let list = "1.2.3.4:80\nhost.test:8080:bob:pass\nann:x:y@h.test:1\nsocks5://u:p@s.test:1080/\n# note\n[2001:db8::1]:3128";
        let parsed = parse_proxies(list, false);
        assert!(parsed.rejected.is_empty(), "{:?}", parsed.rejected);
        let ends: Vec<String> = parsed.proxies.iter().map(Proxy::endpoint).collect();
        assert_eq!(
            ends,
            [
                "http://1.2.3.4:80",
                "http://host.test:8080",
                "http://h.test:1",
                "socks5://s.test:1080",
                "http://[2001:db8::1]:3128",
            ]
        );
        assert_eq!(parsed.proxies[1].login, Some(("bob".into(), "pass".into())));
        assert_eq!(parsed.proxies[2].login, Some(("ann".into(), "x:y".into())));
    }

    #[test]
    fn json_and_default_type() {
        let text = r#"[{"ip":"1.2.3.4","port":"80","protocols":["socks5"]},"5.6.7.8:9",{"host":"a.test","port":1,"username":"u","password":"p"}]"#;
        let parsed = parse_proxies(text, true);
        assert_eq!(parsed.proxies.len(), 3);
        assert!(parsed.proxies.iter().all(|p| p.socks));
        assert_eq!(parsed.proxies[2].login, Some(("u".into(), "p".into())));
        assert_eq!(parse_proxies("[1,", false).rejected[0].1, "looks like JSON but doesn't parse");
    }

    #[test]
    fn skipped_lines_say_why() {
        let parsed = parse_proxies("a.test:80\na.test:80\nsocks4://b.test:1\nnonsense\nc.test:70000\nbad_host!:1", false);
        let reasons: Vec<&str> = parsed.rejected.iter().map(|(_, why)| why.as_str()).collect();
        assert_eq!(parsed.proxies.len(), 1);
        assert_eq!(
            reasons,
            [
                "duplicate",
                "SOCKS4 isn't supported yet — use SOCKS5 or HTTP",
                "expected host:port",
                "port 70000 is out of range",
                "“bad_host!” isn't a host name or address",
            ]
        );
    }
}

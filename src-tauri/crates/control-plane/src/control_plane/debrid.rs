//! Services that turn a file host's link into a fast one, through their public interfaces. The link they return is
//! as good as a password, so only its host is told.

use super::keychain::Keychain;
use super::store::RustTaskStore;
use crate::archive::ranges::{Way, Web};
use serde_json::{json, Value};
use std::time::Duration;
use url::Url;

const SERVICES: &[&str] = &["real-debrid", "alldebrid", "premiumize", "torbox", "mega-debrid"];

#[derive(Debug, PartialEq)]
struct Found {
    url: String,
    filename: Option<String>,
    size: Option<u64>,
    host: Option<String>,
}

pub(super) fn unlock(store: &RustTaskStore, keys: &Keychain, way: Way, params: &Value) -> Result<Value, String> {
    let link = address(params["url"].as_str().unwrap_or_default())?;
    let wanted = params["provider_id"].as_str().unwrap_or_default().trim().to_lowercase();
    let id = |a: &Value| a["provider_id"].as_str().unwrap_or_default().to_lowercase();
    let account = store.list_accounts()?.into_iter()
        .find(|a| a["enabled"] != false && SERVICES.contains(&id(a).as_str()) && (wanted.is_empty() || id(a) == wanted))
        .ok_or("no enabled debrid account configured")?;
    let service = id(&account);
    let token = match account["credential_ref"].as_str().filter(|r| !r.is_empty()) {
        Some(reference) => keys.resolve(reference)?.filter(|t| !t.is_empty()),
        None => None,
    }.ok_or_else(|| format!("debrid account for {service} has no stored API token"))?;
    let (status, body) = Web::new(way)?.ask(|client| request(client, &service, &token, &link), Duration::from_secs(20))
        .map_err(|e| format!("debrid request failed: {e}"))?;
    if status >= 400 {
        return Err(format!("debrid API returned HTTP {status}"));
    }
    let answer = serde_json::from_slice(&body).map_err(|_| "debrid request failed: the answer is not JSON")?;
    let found = read(&service, &answer)?;
    Ok(json!({ "unlocked": true, "provider_id": service, "filename": found.filename, "size": found.size, "host": found.host, "masked_url": masked(&found.url) }))
}

fn address(typed: &str) -> Result<String, String> {
    let typed = typed.trim();
    let whole = if let Some(rest) = typed.strip_prefix("//") { format!("https://{rest}") } else if typed.contains("://") { typed.into() } else { format!("https://{typed}") };
    let fine = Url::parse(&whole).is_ok_and(|u| matches!(u.scheme(), "http" | "https" | "ftp") && u.host_str().is_some());
    if fine { Ok(whole) } else { Err("download URL must include a valid HTTP, HTTPS, or FTP host".into()) }
}

fn request(client: &reqwest::Client, service: &str, token: &str, link: &str) -> reqwest::RequestBuilder {
    let form = |pairs: &[(&str, &str)]| url::form_urlencoded::Serializer::new(String::new()).extend_pairs(pairs).finish();
    let post_form = |address: &str, pairs: &[(&str, &str)]| {
        client.post(address).header("Content-Type", "application/x-www-form-urlencoded").body(form(pairs))
    };
    let request = match service {
        "real-debrid" => post_form("https://api.real-debrid.com/rest/1.0/unrestrict/link", &[("link", link)]).bearer_auth(token),
        "alldebrid" => client.get(format!("https://api.alldebrid.com/v4/link/unlock?{}", form(&[("agent", "MossDL"), ("apikey", token), ("link", link)]))),
        "premiumize" => post_form("https://www.premiumize.me/api/transfer/directdl", &[("apikey", token), ("src", link)]),
        "torbox" => client.post("https://api.torbox.app/v1/api/webdl/requestdl").bearer_auth(token)
            .header("Content-Type", "application/json").body(json!({ "link": link }).to_string()),
        _ => post_form(&format!("https://www.mega-debrid.eu/api.php?{}", form(&[("action", "getLink"), ("token", token)])), &[("link", link)]),
    };
    request.header("Accept", "application/json").header("User-Agent", "MossDL/0.4")
}

fn read(service: &str, answer: &Value) -> Result<Found, String> {
    let text = |v: &Value| v.as_str().filter(|s| !s.is_empty()).map(String::from);
    let (name, fine, why, data, link) = match service {
        "real-debrid" => ("Real-Debrid", true, None, answer, "download"),
        "alldebrid" => ("AllDebrid", answer["status"] == "success", text(&answer["error"]["message"]), &answer["data"], "link"),
        "premiumize" => ("Premiumize", answer["status"] == "success", text(&answer["message"]), answer, "location"),
        "torbox" => ("TorBox", answer["success"] == true, text(&answer["detail"]).or(text(&answer["error"])), answer, "data"),
        _ => ("Mega-Debrid", answer["response_code"] == "ok", text(&answer["response_text"]), answer, "debridLink"),
    };
    if !fine {
        return Err(why.unwrap_or_else(|| format!("{name} unlock failed")));
    }
    let url = data[link].as_str().unwrap_or_default().trim();
    if !url.starts_with("https://") && !url.starts_with("http://") {
        return Err(if service == "real-debrid" { text(&answer["error"]) } else { None }.unwrap_or_else(|| format!("{name} returned no direct link")));
    }
    let more = |key: &str| if service == "torbox" { &Value::Null } else { &data[key] };
    Ok(Found { url: url.into(), filename: text(more("filename")), size: more("filesize").as_u64(), host: text(more("host")) })
}

fn masked(url: &str) -> String {
    match Url::parse(url) {
        Ok(url) if url.host_str().is_some() => format!("{}://{}/***", url.scheme(), url.host_str().unwrap_or_default()),
        _ => "***".into(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_service_is_read_in_its_own_words() {
        let found = |service: &str, answer: Value| read(service, &answer);
        let whole = Found { url: "https://x.test/f?key=1".into(), filename: Some("f".into()), size: Some(5), host: Some("h".into()) };
        let u = "https://x.test/f?key=1";
        assert_eq!(found("real-debrid", json!({ "download": u, "filename": "f", "filesize": 5, "host": "h" })).unwrap(), whole);
        assert_eq!(found("alldebrid", json!({ "status": "success", "data": { "link": u, "filename": "f", "filesize": 5, "host": "h" } })).unwrap(), whole);
        assert_eq!(found("premiumize", json!({ "status": "success", "location": u, "filename": "f", "filesize": 5 })).unwrap(), Found { host: None, ..found("real-debrid", json!({ "download": u, "filename": "f", "filesize": 5 })).unwrap() });
        assert_eq!(found("torbox", json!({ "success": true, "data": u })).unwrap().url, u);
        assert_eq!(found("mega-debrid", json!({ "response_code": "ok", "debridLink": u, "filename": "f" })).unwrap().filename.as_deref(), Some("f"));
        assert_eq!(found("alldebrid", json!({ "status": "error", "error": { "message": "Bad key" } })).unwrap_err(), "Bad key");
        assert_eq!(found("real-debrid", json!({ "error": "hoster_unavailable" })).unwrap_err(), "hoster_unavailable");
        assert_eq!(found("torbox", json!({ "success": false })).unwrap_err(), "TorBox unlock failed");
        assert_eq!(found("premiumize", json!({ "status": "success", "location": "ftp://x" })).unwrap_err(), "Premiumize returned no direct link");
        assert_eq!(masked(u), "https://x.test/***");
    }

    #[test]
    fn the_key_goes_where_each_service_expects_it_and_a_refusal_does_not_repeat_it() {
        let client = reqwest::Client::new();
        for service in SERVICES {
            let sent = request(&client, service, "K&Y", "https://h.test/a?b=c&d").build().unwrap();
            let body = sent.body().and_then(|b| b.as_bytes()).map(|b| String::from_utf8_lossy(b).into_owned()).unwrap_or_default();
            let bearer = sent.headers().get("authorization").is_some_and(|v| v == "Bearer K&Y");
            assert_eq!((bearer, sent.url().scheme()), (matches!(*service, "real-debrid" | "torbox"), "https"));
            let all = format!("{} {body}", sent.url());
            assert_eq!(all.contains("K%26Y"), !bearer, "{service}: {all}");
            assert!(all.contains("https%3A%2F%2Fh.test%2Fa%3Fb%3Dc%26d") || all.contains("https://h.test/a?b=c&d"), "{service}: {all}");
        }
    }
}

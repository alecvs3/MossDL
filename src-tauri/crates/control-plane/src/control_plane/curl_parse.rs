//! Pure-Rust DevTools "Copy as cURL" interpreter (bash & Windows cmd).
//! Extracts URL, HTTP method, headers, cookies, referer, user-agent, proxy,
//! Basic auth, and output filename without spawning Python or a shell.

use base64::{engine::general_purpose::STANDARD as B64, Engine as _};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct BasicAuth {
    pub username: String,
    pub password: String,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ParsedCurl {
    pub url: String,
    pub method: String,
    pub headers: BTreeMap<String, String>,
    pub cookies: Option<String>,
    pub referer: Option<String>,
    pub user_agent: Option<String>,
    pub proxy: Option<String>,
    pub basic_auth: Option<BasicAuth>,
    pub output_filename: Option<String>,
    pub insecure: bool,
}

/// Quick check for whether pasted text looks like a DevTools cURL command.
pub fn looks_like_curl(input: &str) -> bool {
    let first = input.trim_start().split_whitespace().next().unwrap_or("");
    let lower = first.to_ascii_lowercase();
    lower == "curl" || lower == "curl.exe"
}

/// Parse a DevTools cURL snippet (bash or Windows cmd) into structured download inputs.
pub fn parse_curl(input: &str) -> Result<ParsedCurl, String> {
    let tokens = tokenize_curl(input)?;
    let first = tokens.first().map(|s| s.to_ascii_lowercase()).unwrap_or_default();
    if first != "curl" && first != "curl.exe" {
        return Err("Input does not start with a curl command".into());
    }

    let mut url: Option<String> = None;
    let mut method = String::from("GET");
    let mut headers = BTreeMap::new();
    let mut cookies: Option<String> = None;
    let mut referer: Option<String> = None;
    let mut user_agent: Option<String> = None;
    let mut proxy: Option<String> = None;
    let mut basic_auth: Option<BasicAuth> = None;
    let mut output_filename: Option<String> = None;
    let mut insecure = false;

    let mut i = 1;
    while i < tokens.len() {
        let tok = tokens[i].as_str();
        let next = |idx: &mut usize| -> Option<String> {
            *idx += 1;
            tokens.get(*idx).cloned()
        };
        match tok {
            "-X" | "--request" => {
                if let Some(v) = next(&mut i) {
                    method = v.to_ascii_uppercase();
                }
            }
            "--url" => {
                if let Some(v) = next(&mut i) {
                    url = Some(v);
                }
            }
            "-H" | "--header" => {
                if let Some(h) = next(&mut i) {
                    if let Some((k, v)) = h.split_once(':') {
                        let key = k.trim();
                        let val = v.trim();
                        if !key.is_empty() {
                            match key.to_ascii_lowercase().as_str() {
                                "cookie" => cookies = Some(val.to_string()),
                                "referer" => referer = Some(val.to_string()),
                                "user-agent" => user_agent = Some(val.to_string()),
                                _ => {}
                            }
                            headers.insert(key.to_string(), val.to_string());
                        }
                    }
                }
            }
            "-b" | "--cookie" => {
                if let Some(v) = next(&mut i) {
                    cookies = Some(v.clone());
                    upsert_header_ci(&mut headers, "Cookie", v);
                }
            }
            "-e" | "--referer" => {
                if let Some(v) = next(&mut i) {
                    let clean = v.split(";auto").next().unwrap_or(&v).trim().to_string();
                    if !clean.is_empty() {
                        referer = Some(clean.clone());
                        upsert_header_ci(&mut headers, "Referer", clean);
                    }
                }
            }
            "-A" | "--user-agent" => {
                if let Some(v) = next(&mut i) {
                    user_agent = Some(v.clone());
                    upsert_header_ci(&mut headers, "User-Agent", v);
                }
            }
            "-x" | "--proxy" => {
                if let Some(v) = next(&mut i) {
                    proxy = Some(v);
                }
            }
            "-u" | "--user" => {
                if let Some(v) = next(&mut i) {
                    let (u, p) = v.split_once(':').unwrap_or((v.as_str(), ""));
                    basic_auth = Some(BasicAuth { username: u.to_string(), password: p.to_string() });
                    if !has_header_ci(&headers, "authorization") {
                        let encoded = B64.encode(format!("{u}:{p}"));
                        headers.insert("Authorization".into(), format!("Basic {encoded}"));
                    }
                }
            }
            "-o" | "--output" => {
                if let Some(v) = next(&mut i) {
                    if !v.is_empty() && v != "-" {
                        output_filename = Some(v);
                    }
                }
            }
            "-k" | "--insecure" => insecure = true,
            // Known flags that consume one argument we don't need for download intake
            "-d" | "--data" | "--data-raw" | "--data-binary" | "--data-urlencode" | "-F" | "--form"
            | "--connect-timeout" | "-m" | "--max-time" | "--resolve" | "--interface" | "-U"
            | "--proxy-user" | "--ciphers" | "--cacert" | "--cert" | "--key" => {
                let _ = next(&mut i);
            }
            _ if tok.starts_with("--url=") => url = Some(tok[6..].to_string()),
            _ if tok.starts_with("--proxy=") => proxy = Some(tok[8..].to_string()),
            _ if tok.starts_with("--referer=") => {
                let v = tok[10..].to_string();
                referer = Some(v.clone());
                upsert_header_ci(&mut headers, "Referer", v);
            }
            _ if tok.starts_with('-') => {}
            _ => {
                if url.is_none() && (tok.starts_with("http://") || tok.starts_with("https://")) {
                    url = Some(tok.to_string());
                }
            }
        }
        i += 1;
    }

    let url = url.ok_or_else(|| "No HTTP(S) URL found in cURL command".to_string())?;
    Ok(ParsedCurl {
        url,
        method,
        headers,
        cookies,
        referer,
        user_agent,
        proxy,
        basic_auth,
        output_filename,
        insecure,
    })
}

fn has_header_ci(headers: &BTreeMap<String, String>, target_lower: &str) -> bool {
    headers.keys().any(|k| k.eq_ignore_ascii_case(target_lower))
}

fn upsert_header_ci(headers: &mut BTreeMap<String, String>, canonical: &str, value: String) {
    let existing = headers.keys().find(|k| k.eq_ignore_ascii_case(canonical)).cloned();
    if let Some(k) = existing {
        headers.insert(k, value);
    } else {
        headers.insert(canonical.to_string(), value);
    }
}

/// Shell-aware tokenizer handling bash (`\`, `'...'`, `"..."`, `$'...'`) and Windows cmd (`^`).
fn tokenize_curl(input: &str) -> Result<Vec<String>, String> {
    let is_cmd = input.contains("^\r\n") || input.contains("^\n") || input.contains("^\"");
    let chars: Vec<char> = input.chars().collect();
    let mut out = Vec::new();
    let mut buf = String::new();
    let mut in_token = false;
    let mut i = 0;

    while i < chars.len() {
        let c = chars[i];
        if c.is_whitespace() {
            if in_token {
                out.push(std::mem::take(&mut buf));
                in_token = false;
            }
            i += 1;
            continue;
        }
        // Line continuations: `\` + newline (bash) or `^` + newline (cmd)
        if (c == '\\' || (is_cmd && c == '^')) && i + 1 < chars.len() {
            if chars[i + 1] == '\n' {
                i += 2;
                continue;
            }
            if chars[i + 1] == '\r' && i + 2 < chars.len() && chars[i + 2] == '\n' {
                i += 3;
                continue;
            }
        }
        // Windows cmd caret-quoted argument: ^"..."^" (Chrome/Edge Copy as cURL (cmd))
        if is_cmd && c == '^' && i + 1 < chars.len() && chars[i + 1] == '"' {
            in_token = true;
            i += 2;
            while i < chars.len() {
                if chars[i] == '^' && i + 1 < chars.len() && chars[i + 1] == '"' {
                    i += 2;
                    break;
                }
                if chars[i] == '"' {
                    i += 1;
                    break;
                }
                if chars[i] == '^' && i + 1 < chars.len() {
                    buf.push(chars[i + 1]);
                    i += 2;
                } else {
                    buf.push(chars[i]);
                    i += 1;
                }
            }
            continue;
        }
        // Windows cmd caret escape outside quotes
        if is_cmd && c == '^' && i + 1 < chars.len() {
            in_token = true;
            buf.push(chars[i + 1]);
            i += 2;
            continue;
        }
        // ANSI-C quoting: $'...'
        if c == '$' && i + 1 < chars.len() && chars[i + 1] == '\'' {
            in_token = true;
            i += 2;
            while i < chars.len() && chars[i] != '\'' {
                if chars[i] == '\\' && i + 1 < chars.len() {
                    i += 1;
                    match chars[i] {
                        'n' => buf.push('\n'),
                        'r' => buf.push('\r'),
                        't' => buf.push('\t'),
                        other => buf.push(other),
                    }
                } else {
                    buf.push(chars[i]);
                }
                i += 1;
            }
            if i < chars.len() {
                i += 1;
            }
            continue;
        }
        if c == '\'' {
            in_token = true;
            i += 1;
            while i < chars.len() && chars[i] != '\'' {
                buf.push(chars[i]);
                i += 1;
            }
            if i < chars.len() {
                i += 1;
            }
            continue;
        }
        if c == '"' {
            in_token = true;
            i += 1;
            while i < chars.len() && chars[i] != '"' {
                if is_cmd && chars[i] == '^' && i + 1 < chars.len() {
                    buf.push(chars[i + 1]);
                    i += 2;
                } else if chars[i] == '\\' && i + 1 < chars.len() && matches!(chars[i + 1], '"' | '\\' | '$' | '`') {
                    buf.push(chars[i + 1]);
                    i += 2;
                } else {
                    buf.push(chars[i]);
                    i += 1;
                }
            }
            if i < chars.len() {
                i += 1;
            }
            continue;
        }
        if c == '\\' && i + 1 < chars.len() {
            in_token = true;
            buf.push(chars[i + 1]);
            i += 2;
            continue;
        }
        in_token = true;
        buf.push(c);
        i += 1;
    }
    if in_token {
        out.push(buf);
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_chrome_devtools_bash_curl() {
        let cmd = r#"curl 'https://cdn.example.com/releases/archive.part01.rar?token=abc' \
  -H 'accept: */*' \
  -H 'referer: https://example.com/downloads' \
  -H 'user-agent: Mozilla/5.0' \
  -b 'session=xyz123; theme=dark' \
  -x 'http://127.0.0.1:8080' \
  -u 'alice:s3cr3t' \
  -o 'archive.part01.rar' \
  --compressed"#;

        assert!(looks_like_curl(cmd));
        let parsed = parse_curl(cmd).expect("parse bash curl");
        assert_eq!(parsed.url, "https://cdn.example.com/releases/archive.part01.rar?token=abc");
        assert_eq!(parsed.method, "GET");
        assert_eq!(parsed.referer.as_deref(), Some("https://example.com/downloads"));
        assert_eq!(parsed.user_agent.as_deref(), Some("Mozilla/5.0"));
        assert_eq!(parsed.cookies.as_deref(), Some("session=xyz123; theme=dark"));
        assert_eq!(parsed.proxy.as_deref(), Some("http://127.0.0.1:8080"));
        assert_eq!(parsed.output_filename.as_deref(), Some("archive.part01.rar"));
        assert_eq!(
            parsed.basic_auth,
            Some(BasicAuth { username: "alice".into(), password: "s3cr3t".into() })
        );
        assert_eq!(
            parsed.headers.get("Authorization").map(String::as_str),
            Some("Basic YWxpY2U6czNjcjN0")
        );
        assert_eq!(
            parsed.headers.get("Cookie").map(String::as_str),
            Some("session=xyz123; theme=dark")
        );
    }

    #[test]
    fn parses_windows_cmd_curl() {
        let cmd = "curl ^\"https://files.example.org/data.bin?a=1^&b=2^\" ^\r\n  -H ^\"Referer: https://files.example.org/^\" ^\r\n  -H ^\"Cookie: sid=42^\"";
        let parsed = parse_curl(cmd).expect("parse cmd curl");
        assert_eq!(parsed.url, "https://files.example.org/data.bin?a=1&b=2");
        assert_eq!(parsed.referer.as_deref(), Some("https://files.example.org/"));
        assert_eq!(parsed.cookies.as_deref(), Some("sid=42"));
    }

    #[test]
    fn parses_ansi_c_quotes_and_flag_forms() {
        let cmd = r#"curl --url='https://dl.test/file.iso' -e 'https://ref.test/page;auto' -A $'CustomAgent/1.0' -k"#;
        let parsed = parse_curl(cmd).expect("parse ansi-c curl");
        assert_eq!(parsed.url, "https://dl.test/file.iso");
        assert_eq!(parsed.referer.as_deref(), Some("https://ref.test/page"));
        assert_eq!(parsed.user_agent.as_deref(), Some("CustomAgent/1.0"));
        assert!(parsed.insecure);
    }

    #[test]
    fn rejects_non_curl_input() {
        assert!(!looks_like_curl("https://example.com/file.zip"));
        assert!(parse_curl("https://example.com/file.zip").is_err());
    }
}

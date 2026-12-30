//! Unified secret redaction and bounded `engine.jsonl` tail reader for `dev_log`.

use serde_json::{Map, Value};
use std::fs::File;
use std::io::{BufRead, BufReader, Seek, SeekFrom};
use std::path::Path;
use url::Url;

const EXACT_SECRET_KEYS: &[&str] = &[
    "authorization", "cookie", "cookies", "set-cookie", "password", "token", "tokens",
    "secret", "secrets", "sig", "signature", "signed_url", "credential",
    "credential_ref", "api_key", "apikey", "x-api-key", "bearer", "session",
    "session_id", "auth", "key", "expires", "access_token", "refresh_token",
    "x-amz-signature", "x-amz-credential", "x-amz-security-token",
];

const SECRET_SUBSTRINGS: &[&str] = &[
    "password", "token", "secret", "cookie", "api_key", "apikey", "credential",
    "session_id", "bearer", "authorization", "continuation", "signature", "x-amz-",
];

pub fn is_secret_key(key: &str) -> bool {
    let lower = key.to_ascii_lowercase();
    EXACT_SECRET_KEYS.iter().any(|&k| k == lower)
        || SECRET_SUBSTRINGS.iter().any(|&sub| lower.contains(sub))
}

pub fn redact_value(value: &Value) -> Value {
    match value {
        Value::Object(map) => {
            let mut out = Map::with_capacity(map.len());
            for (k, v) in map {
                if is_secret_key(k) {
                    out.insert(k.clone(), Value::String("[REDACTED]".to_string()));
                } else {
                    out.insert(k.clone(), redact_value(v));
                }
            }
            Value::Object(out)
        }
        Value::Array(items) => Value::Array(items.iter().map(redact_value).collect()),
        Value::String(s) => Value::String(redact_string(s)),
        other => other.clone(),
    }
}

pub fn redact_string(input: &str) -> String {
    if input.is_empty() {
        return String::new();
    }
    let mut out = if input.contains("://") {
        redact_embedded_urls(input)
    } else {
        input.to_string()
    };
    let lower = out.to_ascii_lowercase();
    if lower.contains("bearer ")
        || lower.contains("authorization:")
        || lower.contains("authorization=")
        || lower.contains("cookie:")
        || lower.contains("set-cookie:")
        || lower.contains("x-api-key:")
    {
        out = redact_inline_headers_and_bearer(&out);
    }
    out
}

fn is_url_boundary(ch: char) -> bool {
    ch.is_whitespace() || matches!(ch, '"' | '\'' | '<' | '>' | ')' | ']' | ',')
}

fn redact_embedded_urls(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    let mut rest = input;
    while !rest.is_empty() {
        let lower = rest.to_ascii_lowercase();
        let next = ["https://", "http://", "ftp://", "socks5://", "socks5h://"]
            .into_iter()
            .filter_map(|p| lower.find(p))
            .min();
        let Some(pos) = next else {
            out.push_str(rest);
            break;
        };
        out.push_str(&rest[..pos]);
        let url_start = &rest[pos..];
        let end = url_start.find(is_url_boundary).unwrap_or(url_start.len());
        out.push_str(&redact_url(&url_start[..end]));
        rest = &url_start[end..];
    }
    out
}

fn redact_inline_headers_and_bearer(input: &str) -> String {
    let mut result = redact_keyword_value(input, "bearer ", false);
    for header in ["authorization:", "authorization=", "set-cookie:", "cookie:", "x-api-key:"] {
        result = redact_keyword_value(&result, header, header.ends_with(':'));
    }
    result
}

fn redact_keyword_value(input: &str, keyword_lower: &str, to_line_or_semi: bool) -> String {
    let mut out = String::with_capacity(input.len());
    let mut rest = input;
    while !rest.is_empty() {
        let lower = rest.to_ascii_lowercase();
        let Some(pos) = lower.find(keyword_lower) else {
            out.push_str(rest);
            break;
        };
        // Avoid matching in the middle of an unrelated word
        let valid_start = pos == 0
            || !rest[..pos]
                .chars()
                .next_back()
                .is_some_and(|c| c.is_ascii_alphanumeric() || c == '_');
        let prefix_end = pos + keyword_lower.len();
        if !valid_start {
            out.push_str(&rest[..prefix_end]);
            rest = &rest[prefix_end..];
            continue;
        }
        out.push_str(&rest[..prefix_end]);
        let after = &rest[prefix_end..];
        let leading_ws = after.len() - after.trim_start_matches(' ').len();
        out.push_str(&after[..leading_ws]);
        let val_slice = &after[leading_ws..];
        let val_end = if to_line_or_semi {
            val_slice.find(['\r', '\n', ';']).unwrap_or(val_slice.len())
        } else {
            val_slice
                .find(|c: char| c.is_whitespace() || matches!(c, ',' | ';' | '"' | '\'' | ')' | ']'))
                .unwrap_or(val_slice.len())
        };
        out.push_str("[REDACTED]");
        rest = &val_slice[val_end..];
    }
    out
}

fn redact_url(raw: &str) -> String {
    let Ok(mut parsed) = Url::parse(raw) else {
        return raw.to_string();
    };
    if parsed.password().is_some() {
        let _ = parsed.set_password(Some("REDACTED"));
    }
    let pairs: Vec<(String, String)> = parsed
        .query_pairs()
        .map(|(k, v)| {
            if is_secret_key(&k) {
                (k.into_owned(), "REDACTED".to_string())
            } else {
                (k.into_owned(), v.into_owned())
            }
        })
        .collect();
    if !pairs.is_empty() {
        let mut qp = parsed.query_pairs_mut();
        qp.clear();
        for (k, v) in pairs {
            qp.append_pair(&k, &v);
        }
    }
    parsed.to_string()
}

/// Read recent structured records from Python's `<data_dir>/logs/engine.jsonl` tail.
pub fn read_engine_jsonl_tail(
    data_dir: &Path,
    min_epoch_ms: Option<u64>,
    since_id: Option<u64>,
    min_level_weight: u8,
    subsystem_match: impl Fn(&str) -> bool,
    tail_bytes: u64,
    limit: usize,
) -> (Vec<Value>, u64) {
    let path = data_dir.join("logs").join("engine.jsonl");
    let Ok(mut file) = File::open(&path) else {
        return (Vec::new(), since_id.unwrap_or(0));
    };
    let size = file.metadata().map(|m| m.len()).unwrap_or(0);
    if size > tail_bytes {
        if file.seek(SeekFrom::Start(size - tail_bytes)).is_ok() {
            let mut reader = BufReader::new(file);
            let mut discard = String::new();
            let _ = reader.read_line(&mut discard);
            return collect_engine_lines(reader, min_epoch_ms, since_id, min_level_weight, subsystem_match, limit);
        }
    }
    collect_engine_lines(
        BufReader::new(file),
        min_epoch_ms,
        since_id,
        min_level_weight,
        subsystem_match,
        limit,
    )
}

fn collect_engine_lines(
    reader: BufReader<File>,
    min_epoch_ms: Option<u64>,
    since_id: Option<u64>,
    min_level_weight: u8,
    subsystem_match: impl Fn(&str) -> bool,
    limit: usize,
) -> (Vec<Value>, u64) {
    let mut out = Vec::new();
    let mut max_id = since_id.unwrap_or(0);
    for line in reader.lines().map_while(Result::ok) {
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let Ok(mut obj) = serde_json::from_str::<Value>(trimmed) else {
            continue;
        };
        let Some(map) = obj.as_object_mut() else {
            continue;
        };
        let id = map.get("id").and_then(Value::as_u64).unwrap_or(0);
        if id > max_id {
            max_id = id;
        }
        if let Some(s) = since_id {
            if id <= s {
                continue;
            }
        }
        let epoch_ms = map.get("epoch_ms").and_then(Value::as_u64).unwrap_or(0);
        if let Some(min_ms) = min_epoch_ms {
            if epoch_ms < min_ms {
                continue;
            }
        }
        let lvl = map.get("level").and_then(Value::as_str).unwrap_or("INFO");
        if super::dev_log::level_weight(lvl) < min_level_weight {
            continue;
        }
        let sub = map.get("subsystem").and_then(Value::as_str).unwrap_or("");
        if !subsystem_match(sub) {
            continue;
        }
        map.entry("source").or_insert_with(|| Value::String("engine".to_string()));
        out.push(obj);
    }
    if limit > 0 && out.len() > limit {
        out = out.split_off(out.len() - limit);
    }
    (out, max_id)
}

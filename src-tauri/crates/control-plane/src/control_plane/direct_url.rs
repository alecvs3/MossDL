//! Direct-URL HTTP fast path: lightweight HEAD / Range=0-0 probe and
//! `transfer-core` JSON-RPC `download` param builder (with Wave 1C skip-probe).

use reqwest::header::{
    HeaderMap, ACCEPT_RANGES, CONTENT_DISPOSITION, CONTENT_LENGTH, CONTENT_RANGE, CONTENT_TYPE,
    RANGE,
};
use reqwest::StatusCode;
use serde::{Deserialize, Serialize};
use serde_json::json;
use std::path::Path;
use url::Url;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DirectProbeMeta {
    pub final_url: String,
    pub filename: String,
    pub size: Option<u64>,
    pub accept_ranges: bool,
    pub content_type: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum DirectFastPathDecision {
    Ready(DirectProbeMeta),
    EscalateToPython { reason: String },
}

pub async fn probe_direct_url(client: &reqwest::Client, url: &str) -> DirectFastPathDecision {
    let mut resp = match client.head(url).send().await {
        Ok(r) => r,
        Err(err) => {
            return DirectFastPathDecision::EscalateToPython {
                reason: format!("[DIRECT_FASTPATH_ESCALATE_PYTHON] head_error={err}"),
            };
        }
    };

    if matches!(
        resp.status(),
        StatusCode::METHOD_NOT_ALLOWED | StatusCode::NOT_IMPLEMENTED
    ) {
        resp = match client.get(url).header(RANGE, "bytes=0-0").send().await {
            Ok(r) => r,
            Err(err) => {
                return DirectFastPathDecision::EscalateToPython {
                    reason: format!("[DIRECT_FASTPATH_ESCALATE_PYTHON] range_get_error={err}"),
                };
            }
        };
    }

    let status = resp.status();
    if matches!(
        status,
        StatusCode::FORBIDDEN | StatusCode::TOO_MANY_REQUESTS | StatusCode::SERVICE_UNAVAILABLE
    ) || !status.is_success()
    {
        return DirectFastPathDecision::EscalateToPython {
            reason: format!("[DIRECT_FASTPATH_ESCALATE_PYTHON] status={}", status.as_u16()),
        };
    }

    let headers = resp.headers();
    let content_type = header_str(headers, &CONTENT_TYPE).map(|s| s.to_string());
    if let Some(ref ct) = content_type {
        let mime = ct.split(';').next().unwrap_or("").trim().to_ascii_lowercase();
        if mime == "text/html" || mime == "application/xhtml+xml" {
            return DirectFastPathDecision::EscalateToPython {
                reason: "[DIRECT_FASTPATH_ESCALATE_PYTHON] html_content_type".into(),
            };
        }
    }

    let final_url = resp.url().to_string();
    let accept_ranges = status == StatusCode::PARTIAL_CONTENT
        || header_str(headers, &ACCEPT_RANGES)
            .is_some_and(|v| v.to_ascii_lowercase().contains("bytes"));
    let size = extract_size(status, headers);
    let filename = extract_filename(headers, &final_url);

    DirectFastPathDecision::Ready(DirectProbeMeta {
        final_url,
        filename,
        size,
        accept_ranges,
        content_type,
    })
}

pub fn build_transfer_core_download_params(
    task_id: &str,
    meta: &DirectProbeMeta,
    destination_dir: &Path,
) -> serde_json::Value {
    json!({
        "url": meta.final_url,
        "root": destination_dir.to_string_lossy(),
        "relative_path": meta.filename,
        "headers": {},
        "size": meta.size,
        "known_size": meta.size,
        "known_accept_ranges": meta.accept_ranges,
        "transfer_id": task_id,
    })
}

fn header_str<'a>(headers: &'a HeaderMap, name: &reqwest::header::HeaderName) -> Option<&'a str> {
    headers.get(name).and_then(|v| v.to_str().ok())
}

fn extract_size(status: StatusCode, headers: &HeaderMap) -> Option<u64> {
    if let Some(cr) = header_str(headers, &CONTENT_RANGE) {
        if let Some((_, total)) = cr.rsplit_once('/') {
            if let Ok(n) = total.trim().parse::<u64>() {
                return Some(n);
            }
        }
    }
    if status == StatusCode::PARTIAL_CONTENT {
        return None;
    }
    header_str(headers, &CONTENT_LENGTH).and_then(|v| v.trim().parse::<u64>().ok())
}

fn extract_filename(headers: &HeaderMap, final_url: &str) -> String {
    if let Some(cd) = header_str(headers, &CONTENT_DISPOSITION) {
        if let Some(name) = parse_content_disposition_filename(cd) {
            let clean = sanitize_filename(&name);
            if !clean.is_empty() {
                return clean;
            }
        }
    }
    if let Ok(parsed) = Url::parse(final_url) {
        if let Some(seg) = parsed.path_segments().and_then(|s| s.filter(|x| !x.is_empty()).last()) {
            let clean = sanitize_filename(&percent_decode(seg));
            if !clean.is_empty() {
                return clean;
            }
        }
    }
    "download.bin".to_string()
}

fn parse_content_disposition_filename(header: &str) -> Option<String> {
    for part in header.split(';').skip(1) {
        let trimmed = part.trim();
        let lower = trimmed.to_ascii_lowercase();
        if lower.starts_with("filename*=") {
            let val = trimmed.split_once('=')?.1.trim().trim_matches('"');
            let encoded = val.split_once("''").map(|(_, rest)| rest).unwrap_or(val);
            return Some(percent_decode(encoded));
        }
    }
    for part in header.split(';').skip(1) {
        let trimmed = part.trim();
        let lower = trimmed.to_ascii_lowercase();
        if lower.starts_with("filename=") {
            let val = trimmed.split_once('=')?.1.trim().trim_matches('"');
            if !val.is_empty() {
                return Some(val.to_string());
            }
        }
    }
    None
}

fn percent_decode(input: &str) -> String {
    let bytes = input.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'%' && i + 2 < bytes.len() {
            if let Ok(hex) = std::str::from_utf8(&bytes[i + 1..i + 3]) {
                if let Ok(val) = u8::from_str_radix(hex, 16) {
                    out.push(val);
                    i += 3;
                    continue;
                }
            }
        }
        out.push(bytes[i]);
        i += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn sanitize_filename(raw: &str) -> String {
    let base = raw.rsplit(['/', '\\']).next().unwrap_or(raw).trim();
    base.chars()
        .map(|c| if matches!(c, '<' | '>' | ':' | '"' | '|' | '?' | '*') || c.is_control() { '_' } else { c })
        .collect::<String>()
        .trim_matches('.')
        .to_string()
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::{AsyncReadExt, AsyncWriteExt};
    use tokio::net::TcpListener;

    async fn spawn_mock_server(handler: fn(&str) -> String) -> String {
        let listener = TcpListener::bind("127.0.0.1:0").await.expect("bind");
        let addr = listener.local_addr().expect("addr");
        tokio::spawn(async move {
            loop {
                let Ok((mut stream, _)) = listener.accept().await else { break };
                let mut buf = [0u8; 2048];
                let n = stream.read(&mut buf).await.unwrap_or(0);
                let req = String::from_utf8_lossy(&buf[..n]);
                let first_line = req.lines().next().unwrap_or("");
                let resp = handler(first_line);
                let _ = stream.write_all(resp.as_bytes()).await;
                let _ = stream.shutdown().await;
            }
        });
        format!("http://{addr}")
    }

    #[tokio::test]
    async fn probes_direct_binary_html_and_403() {
        let base = spawn_mock_server(|req_line| {
            if req_line.starts_with("HEAD /file.bin") {
                "HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nContent-Length: 4096\r\nAccept-Ranges: bytes\r\nContent-Disposition: attachment; filename=\"release-v1.zip\"\r\nConnection: close\r\n\r\n".into()
            } else if req_line.starts_with("HEAD /nohead.bin") {
                "HTTP/1.1 405 Method Not Allowed\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".into()
            } else if req_line.starts_with("GET /nohead.bin") {
                "HTTP/1.1 206 Partial Content\r\nContent-Type: application/zip\r\nContent-Range: bytes 0-0/8192\r\nContent-Length: 1\r\nConnection: close\r\n\r\nx".into()
            } else if req_line.starts_with("HEAD /page") {
                "HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: 512\r\nConnection: close\r\n\r\n".into()
            } else {
                "HTTP/1.1 403 Forbidden\r\nContent-Type: text/html\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".into()
            }
        }).await;

        let client = reqwest::Client::builder().no_proxy().build().expect("client");

        match probe_direct_url(&client, &format!("{base}/file.bin")).await {
            DirectFastPathDecision::Ready(meta) => {
                assert_eq!(meta.filename, "release-v1.zip");
                assert_eq!(meta.size, Some(4096));
                assert!(meta.accept_ranges);
                let params = build_transfer_core_download_params("task-42", &meta, Path::new("/dl"));
                assert_eq!(params["known_size"], json!(4096));
                assert_eq!(params["known_accept_ranges"], json!(true));
                assert_eq!(params["transfer_id"], json!("task-42"));
                assert_eq!(params["relative_path"], json!("release-v1.zip"));
            }
            other => panic!("expected Ready, got {other:?}"),
        }

        match probe_direct_url(&client, &format!("{base}/nohead.bin")).await {
            DirectFastPathDecision::Ready(meta) => {
                assert_eq!(meta.filename, "nohead.bin");
                assert_eq!(meta.size, Some(8192));
                assert!(meta.accept_ranges);
            }
            other => panic!("expected Ready after 405->206 fallback, got {other:?}"),
        }

        match probe_direct_url(&client, &format!("{base}/page")).await {
            DirectFastPathDecision::EscalateToPython { reason } => {
                assert!(reason.contains("html_content_type"), "{reason}");
            }
            other => panic!("expected EscalateToPython for HTML, got {other:?}"),
        }

        match probe_direct_url(&client, &format!("{base}/blocked")).await {
            DirectFastPathDecision::EscalateToPython { reason } => {
                assert!(reason.contains("status=403"), "{reason}");
            }
            other => panic!("expected EscalateToPython for 403, got {other:?}"),
        }
    }
}

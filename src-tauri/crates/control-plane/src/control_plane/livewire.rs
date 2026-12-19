//! LiveWire real-time dev telemetry hub (debug / MOSSDL_LIVEWIRE=1 only).
//!
//! Binds a localhost-only ephemeral HTTP/1.1 + Server-Sent Events (SSE) server
//! authenticated with a per-session 256-bit bearer token written to
//! `<data_dir>/logs/livewire.json`. Streams `DevLogRecord`s from `DevLogSink`
//! with sub-5ms latency and persists 30-second Flight Recorder bundles.

use crate::control_plane::dev_log::{now_utc_iso_and_ms, redact_value, DevLogSink};
use base64::Engine as _;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::broadcast;

const FLIGHT_WINDOW_MS: u64 = 30_000;
const MAX_BODY_BYTES: usize = 12 * 1024 * 1024; // 12 MiB (accommodates PNG screenshots)

pub fn is_livewire_enabled() -> bool {
    if let Ok(val) = std::env::var("MOSSDL_LIVEWIRE") {
        let v = val.trim().to_ascii_lowercase();
        if matches!(v.as_str(), "0" | "false" | "no" | "off") {
            return false;
        }
        if matches!(v.as_str(), "1" | "true" | "yes" | "on") {
            return true;
        }
    }
    cfg!(debug_assertions)
}

pub struct LiveWireHub {
    dev_log: Arc<DevLogSink>,
    port: u16,
    token: String,
    bundles_dir: PathBuf,
    meta_path: PathBuf,
    shutdown: Arc<AtomicBool>,
}

impl LiveWireHub {
    /// Start the LiveWire hub on `127.0.0.1:0` and write `logs/livewire.json`.
    pub fn start(dev_log: Arc<DevLogSink>) -> Result<Arc<Self>, String> {
        let listener = std::net::TcpListener::bind("127.0.0.1:0")
            .map_err(|e| format!("livewire bind failed: {e}"))?;
        listener
            .set_nonblocking(true)
            .map_err(|e| format!("livewire nonblocking failed: {e}"))?;
        let port = listener
            .local_addr()
            .map_err(|e| format!("livewire local_addr failed: {e}"))?
            .port();

        let token = generate_session_token(dev_log.session_id(), port);
        let logs_dir = dev_log.data_dir().join("logs");
        let bundles_dir = logs_dir.join("bundles");
        let _ = fs::create_dir_all(&bundles_dir);
        let meta_path = logs_dir.join("livewire.json");
        let (started_at, started_epoch_ms) = now_utc_iso_and_ms();

        let meta = json!({
            "host": "127.0.0.1",
            "port": port,
            "token": token,
            "session_id": dev_log.session_id(),
            "pid": std::process::id(),
            "started_at": started_at,
            "started_epoch_ms": started_epoch_ms,
            "bundles_dir": bundles_dir.to_string_lossy(),
            "endpoints": {
                "health": format!("http://127.0.0.1:{port}/health"),
                "stream": format!("http://127.0.0.1:{port}/stream"),
                "ring": format!("http://127.0.0.1:{port}/ring"),
                "bundles": format!("http://127.0.0.1:{port}/bundles"),
                "bundle": format!("http://127.0.0.1:{port}/bundle"),
            }
        });
        if let Ok(serialized) = serde_json::to_string_pretty(&meta) {
            let _ = fs::write(&meta_path, serialized);
        }

        let hub = Arc::new(Self {
            dev_log,
            port,
            token,
            bundles_dir,
            meta_path,
            shutdown: Arc::new(AtomicBool::new(false)),
        });

        let server_hub = Arc::clone(&hub);
        std::thread::Builder::new()
            .name("mossdl-livewire".into())
            .spawn(move || {
                let rt = match tokio::runtime::Builder::new_current_thread()
                    .enable_all()
                    .build()
                {
                    Ok(rt) => rt,
                    Err(_) => return,
                };
                rt.block_on(async move {
                    let Ok(async_listener) = TcpListener::from_std(listener) else {
                        return;
                    };
                    while !server_hub.shutdown.load(Ordering::Acquire) {
                        match async_listener.accept().await {
                            Ok((stream, _addr)) => {
                                let conn_hub = Arc::clone(&server_hub);
                                tokio::spawn(async move {
                                    let _ = handle_connection(stream, conn_hub).await;
                                });
                            }
                            Err(_) => tokio::time::sleep(Duration::from_millis(25)).await,
                        }
                    }
                });
            })
            .map_err(|e| format!("livewire thread spawn failed: {e}"))?;

        Ok(hub)
    }

    pub fn port(&self) -> u16 {
        self.port
    }

    pub fn token(&self) -> &str {
        &self.token
    }

    pub fn bundles_dir(&self) -> &Path {
        &self.bundles_dir
    }

    pub fn status_json(&self) -> Value {
        json!({
            "enabled": true,
            "host": "127.0.0.1",
            "port": self.port,
            "session_id": self.dev_log.session_id(),
            "pid": std::process::id(),
            "ring_len": self.dev_log.ring_len(),
            "subscribers": self.dev_log.subscriber_count(),
            "bundles_dir": self.bundles_dir.to_string_lossy(),
            "meta_path": self.meta_path.to_string_lossy(),
        })
    }

    /// Freeze a 30-second Flight Recorder bundle (+ optional PNG screenshot) to disk
    /// and emit a `livewire:bundle` event so connected watchers wake up immediately.
    pub fn save_bundle(&self, payload: &Value) -> Result<Value, String> {
        let (ts, epoch_ms) = now_utc_iso_and_ms();
        let cutoff = epoch_ms.saturating_sub(FLIGHT_WINDOW_MS);
        let events = self.dev_log.snapshot_since_ms(cutoff);
        let trigger = payload
            .get("trigger")
            .and_then(Value::as_str)
            .unwrap_or("manual");
        let note = payload
            .get("note")
            .and_then(Value::as_str)
            .unwrap_or("");
        let interaction_id = payload
            .get("interaction_id")
            .and_then(Value::as_str)
            .map(String::from);

        let _ = fs::create_dir_all(&self.bundles_dir);
        let stem = format!("bundle-{epoch_ms}");
        let bundle_path = self.bundles_dir.join(format!("{stem}.json"));
        let mut screenshot_path: Option<PathBuf> = None;

        if let Some(raw_b64) = payload.get("screenshot_png_base64").and_then(Value::as_str) {
            let trimmed = raw_b64
                .strip_prefix("data:image/png;base64,")
                .unwrap_or(raw_b64)
                .trim();
            if !trimmed.is_empty() {
                if let Ok(bytes) = base64::engine::general_purpose::STANDARD.decode(trimmed) {
                    let png_path = self.bundles_dir.join(format!("{stem}.png"));
                    if fs::write(&png_path, bytes).is_ok() {
                        screenshot_path = Some(png_path);
                    }
                }
            }
        }

        let ui_state = payload.get("ui_state").map(redact_value);
        let vitals = payload.get("vitals").map(redact_value);

        let bundle = json!({
            "bundle_id": stem,
            "created_at": ts,
            "epoch_ms": epoch_ms,
            "session_id": self.dev_log.session_id(),
            "pid": std::process::id(),
            "trigger": trigger,
            "note": note,
            "interaction_id": interaction_id,
            "screenshot_path": screenshot_path.as_ref().map(|p| p.to_string_lossy().to_string()),
            "ui_state": ui_state,
            "vitals": vitals,
            "window_ms": FLIGHT_WINDOW_MS,
            "event_count": events.len(),
            "events": events,
        });

        let serialized = serde_json::to_string_pretty(&bundle)
            .map_err(|e| format!("bundle serialize failed: {e}"))?;
        fs::write(&bundle_path, serialized)
            .map_err(|e| format!("bundle write failed: {e}"))?;

        let msg = if note.is_empty() {
            format!("Flight Recorder bundle captured ({trigger}, {} events)", events.len())
        } else {
            format!("Flight Recorder bundle captured ({trigger}): {note}")
        };
        let level = if trigger == "error" || trigger == "freeze" {
            "WARN"
        } else {
            "INFO"
        };
        self.dev_log.record_full(
            level,
            "livewire",
            "livewire:bundle",
            &msg,
            None,
            None,
            interaction_id,
            None,
            Some(json!({
                "bundle_id": stem,
                "bundle_path": bundle_path.to_string_lossy(),
                "screenshot_path": screenshot_path.as_ref().map(|p| p.to_string_lossy().to_string()),
                "trigger": trigger,
                "note": note,
                "event_count": events.len(),
            })),
            None,
        );

        Ok(json!({
            "ok": true,
            "bundle_id": stem,
            "bundle_path": bundle_path.to_string_lossy(),
            "screenshot_path": screenshot_path.as_ref().map(|p| p.to_string_lossy().to_string()),
            "event_count": events.len(),
        }))
    }

    pub fn list_bundles(&self) -> Vec<Value> {
        let mut out = Vec::new();
        let Ok(entries) = fs::read_dir(&self.bundles_dir) else {
            return out;
        };
        for entry in entries.flatten() {
            let path = entry.path();
            if path.extension().and_then(|s| s.to_str()) != Some("json") {
                continue;
            }
            let name = path.file_name().and_then(|s| s.to_str()).unwrap_or("").to_string();
            let size = entry.metadata().map(|m| m.len()).unwrap_or(0);
            out.push(json!({ "name": name, "path": path.to_string_lossy(), "bytes": size }));
        }
        out.sort_by(|a, b| {
            b.get("name").and_then(Value::as_str).cmp(&a.get("name").and_then(Value::as_str))
        });
        out
    }
}

impl Drop for LiveWireHub {
    fn drop(&mut self) {
        self.shutdown.store(true, Ordering::Release);
    }
}

fn generate_session_token(session_id: &str, port: u16) -> String {
    let mut hasher = Sha256::new();
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let stack_addr = &nanos as *const u128 as usize;
    hasher.update(session_id.as_bytes());
    hasher.update(port.to_le_bytes());
    hasher.update(std::process::id().to_le_bytes());
    hasher.update(nanos.to_le_bytes());
    hasher.update(stack_addr.to_le_bytes());
    let digest = hasher.finalize();
    digest.iter().map(|b| format!("{b:02x}")).collect()
}

fn parse_query(raw_path: &str) -> (&str, HashMap<String, String>) {
    let Some((path, query)) = raw_path.split_once('?') else {
        return (raw_path, HashMap::new());
    };
    let mut map = HashMap::new();
    for pair in query.split('&') {
        if let Some((k, v)) = pair.split_once('=') {
            map.insert(k.to_string(), v.to_string());
        }
    }
    (path, map)
}

async fn write_http_json(stream: &mut TcpStream, status: &str, body: &Value) -> std::io::Result<()> {
    let payload = serde_json::to_vec(body).unwrap_or_else(|_| b"{}".to_vec());
    let header = format!(
        "HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
        payload.len()
    );
    stream.write_all(header.as_bytes()).await?;
    stream.write_all(&payload).await?;
    stream.flush().await
}

async fn handle_connection(stream: TcpStream, hub: Arc<LiveWireHub>) -> std::io::Result<()> {
    let mut reader = BufReader::new(stream);
    let mut req_line = String::new();
    if reader.read_line(&mut req_line).await? == 0 {
        return Ok(());
    }
    let parts: Vec<&str> = req_line.split_whitespace().collect();
    if parts.len() < 2 {
        return Ok(());
    }
    let method = parts[0];
    let (path, query) = parse_query(parts[1]);

    let mut headers = HashMap::new();
    loop {
        let mut line = String::new();
        if reader.read_line(&mut line).await? == 0 || line == "\r\n" || line == "\n" {
            break;
        }
        if let Some((k, v)) = line.split_once(':') {
            headers.insert(k.trim().to_ascii_lowercase(), v.trim().to_string());
        }
    }

    let provided_token = headers
        .get("authorization")
        .and_then(|v| v.strip_prefix("Bearer ").or_else(|| v.strip_prefix("bearer ")))
        .or_else(|| query.get("token").map(String::as_str))
        .unwrap_or("");

    let mut body_bytes = Vec::new();
    if let Some(len_str) = headers.get("content-length") {
        if let Ok(len) = len_str.parse::<usize>() {
            let capped = len.min(MAX_BODY_BYTES);
            body_bytes.resize(capped, 0);
            if capped > 0 {
                reader.read_exact(&mut body_bytes).await?;
            }
        }
    }

    let mut stream = reader.into_inner();
    if provided_token != hub.token() {
        return write_http_json(&mut stream, "401 Unauthorized", &json!({ "error": "unauthorized" })).await;
    }

    match (method, path) {
        ("GET", "/health") => write_http_json(&mut stream, "200 OK", &hub.status_json()).await,
        ("GET", "/ring") => {
            let since_id = query.get("since_id").and_then(|s| s.parse::<u64>().ok());
            let limit = query.get("limit").and_then(|s| s.parse::<usize>().ok()).unwrap_or(200);
            let events = hub.dev_log.query(since_id, None, None, limit);
            write_http_json(&mut stream, "200 OK", &json!({ "events": events, "count": events.len() })).await
        }
        ("GET", "/bundles") => {
            let bundles = hub.list_bundles();
            write_http_json(&mut stream, "200 OK", &json!({ "bundles": bundles })).await
        }
        ("POST", "/bundle") => {
            let payload: Value = serde_json::from_slice(&body_bytes).unwrap_or_else(|_| json!({}));
            match hub.save_bundle(&payload) {
                Ok(res) => write_http_json(&mut stream, "200 OK", &res).await,
                Err(err) => write_http_json(&mut stream, "500 Internal Server Error", &json!({ "error": err })).await,
            }
        }
        ("GET", "/stream") => {
            let replay = query.get("replay").and_then(|s| s.parse::<usize>().ok()).unwrap_or(0);
            let mut rx = hub.dev_log.subscribe();
            let sse_headers = "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-cache\r\nConnection: keep-alive\r\n\r\n";
            stream.write_all(sse_headers.as_bytes()).await?;
            if replay > 0 {
                for ev in hub.dev_log.query(None, None, None, replay) {
                    if let Ok(line) = serde_json::to_string(&ev) {
                        stream.write_all(format!("data: {line}\n\n").as_bytes()).await?;
                    }
                }
            }
            stream.flush().await?;
            let mut keepalive = tokio::time::interval(Duration::from_secs(15));
            keepalive.tick().await;
            loop {
                tokio::select! {
                    msg = rx.recv() => {
                        match msg {
                            Ok(rec) => {
                                if let Ok(line) = serde_json::to_string(&rec) {
                                    if stream.write_all(format!("data: {line}\n\n").as_bytes()).await.is_err() {
                                        break;
                                    }
                                    let _ = stream.flush().await;
                                }
                            }
                            Err(broadcast::error::RecvError::Lagged(n)) => {
                                let _ = stream.write_all(format!(": lagged {n}\n\n").as_bytes()).await;
                            }
                            Err(broadcast::error::RecvError::Closed) => break,
                        }
                    }
                    _ = keepalive.tick() => {
                        if stream.write_all(b": ping\n\n").await.is_err() {
                            break;
                        }
                    }
                }
            }
            Ok(())
        }
        _ => write_http_json(&mut stream, "404 Not Found", &json!({ "error": "not_found" })).await,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};

    #[test]
    fn livewire_hub_auth_ring_and_bundle_roundtrip() {
        let dir = std::env::temp_dir().join(format!(
            "mossdl-livewire-test-{}",
            SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos()
        ));
        let sink = Arc::new(DevLogSink::new(&dir));
        let hub = LiveWireHub::start(Arc::clone(&sink)).expect("start hub");
        sink.record_full(
            "INFO",
            "ui",
            "ui:click",
            "Tab switch",
            Some("ui-1".into()),
            None,
            Some("ix-7".into()),
            Some(12.5),
            Some(json!({ "tab": "explore", "token": "secret123" })),
            None,
        );

        // Unauthorized request must get 401
        let mut unauth = std::net::TcpStream::connect(("127.0.0.1", hub.port())).unwrap();
        unauth.write_all(b"GET /health HTTP/1.1\r\nHost: localhost\r\n\r\n").unwrap();
        let mut buf = String::new();
        unauth.read_to_string(&mut buf).unwrap();
        assert!(buf.starts_with("HTTP/1.1 401"), "expected 401, got: {buf}");

        // Authorized /ring request returns redacted record with interaction_id
        let mut auth = std::net::TcpStream::connect(("127.0.0.1", hub.port())).unwrap();
        let req = format!(
            "GET /ring?limit=10 HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {}\r\n\r\n",
            hub.token()
        );
        auth.write_all(req.as_bytes()).unwrap();
        let mut ring_buf = String::new();
        auth.read_to_string(&mut ring_buf).unwrap();
        assert!(ring_buf.starts_with("HTTP/1.1 200"), "expected 200, got: {ring_buf}");
        assert!(ring_buf.contains("\"interaction_id\":\"ix-7\""));
        assert!(ring_buf.contains("[REDACTED]"));
        assert!(!ring_buf.contains("secret123"));

        // Save bundle directly and verify file exists
        let res = hub.save_bundle(&json!({ "trigger": "manual", "note": "lag check", "interaction_id": "ix-7" })).unwrap();
        let bpath = res["bundle_path"].as_str().unwrap();
        assert!(Path::new(bpath).is_file());

        let _ = fs::remove_dir_all(&dir);
    }
}

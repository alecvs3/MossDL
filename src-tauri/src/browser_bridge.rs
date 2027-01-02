//! Always-on authenticated loopback bridge for `mossdl-native-host`.
//!
//! Previously, `<data_dir>/browser_bridge.json` was only written by Python's
//! `engine/browser_bridge.py`. With lazy Python enabled in v0.4.x, the browser
//! extension showed "Disconnected" even while MossDL was open and registered
//! until an unrelated action woke Python (GitHub issue #17).
//!
//! This lightweight Rust front-door binds `127.0.0.1:0` immediately at shell
//! startup, answers `hello` handshakes in <1 ms without waking Python, and
//! lazily forwards operational frames (`candidate_batch`, `session_sync`,
//! `challenge_return`, `status`, `events_since`, `acknowledge`) to Python's
//! `browser_bridge_handle` RPC.

use serde_json::{json, Value};
use std::fs;
use std::io::{self, BufReader, BufWriter, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

pub const PROTOCOL_VERSION: &str = "browser-capture/1";
pub const BRIDGE_INFO_FILENAME: &str = "browser_bridge.json";
const MAX_FRAME_BYTES: usize = 4 * 1024 * 1024;
const MAX_AUTH_FRAME_BYTES: usize = 4096;
const MAX_REQUEST_ID_BYTES: usize = 128;
const CAPABILITIES: &[&str] = &[
    "candidate-batches",
    "review",
    "direct-import",
    "replay",
    "session-sync",
    "challenge-return",
];

static CONN_SEQ: AtomicU64 = AtomicU64::new(1);

pub type ForwardFn =
    Arc<dyn Fn(&str, Option<&Value>, Option<&Value>, bool) -> Result<Value, String> + Send + Sync>;

pub struct RustBrowserBridge {
    info_path: PathBuf,
    token: String,
    port: u16,
    stop: Arc<AtomicBool>,
    accept_thread: Mutex<Option<JoinHandle<()>>>,
}

fn constant_time_eq(a: &str, b: &str) -> bool {
    let ab = a.as_bytes();
    let bb = b.as_bytes();
    if ab.len() != bb.len() {
        return false;
    }
    let mut diff = 0u8;
    for (&x, &y) in ab.iter().zip(bb.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

fn read_frame<R: Read>(reader: &mut R, max_bytes: usize) -> io::Result<Option<Vec<u8>>> {
    let mut header = [0u8; 4];
    let mut read = 0usize;
    while read < 4 {
        let n = reader.read(&mut header[read..])?;
        if n == 0 {
            if read == 0 {
                return Ok(None);
            }
            return Err(io::Error::new(
                io::ErrorKind::UnexpectedEof,
                "truncated browser-bridge frame header",
            ));
        }
        read += n;
    }
    let len = u32::from_le_bytes(header) as usize;
    if len > max_bytes {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "browser-bridge frame exceeds limit",
        ));
    }
    let mut payload = vec![0u8; len];
    reader.read_exact(&mut payload)?;
    Ok(Some(payload))
}

fn write_frame<W: Write>(writer: &mut W, value: &Value) -> io::Result<()> {
    let payload = serde_json::to_vec(value)
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
    if payload.len() > MAX_FRAME_BYTES {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "browser-bridge response exceeds 4 MiB limit",
        ));
    }
    let len = (payload.len() as u32).to_le_bytes();
    writer.write_all(&len)?;
    writer.write_all(&payload)?;
    writer.flush()
}

fn protocol_error(request: Option<&Value>, code: &str, message: &str) -> Value {
    let req_id = request.and_then(|v| v.get("request_id")).cloned().unwrap_or(Value::Null);
    let batch_id = request.and_then(|v| v.get("batch_id")).cloned().unwrap_or(Value::Null);
    json!({
        "version": PROTOCOL_VERSION,
        "type": "error",
        "request_id": req_id,
        "batch_id": batch_id,
        "error": {
            "code": code,
            "message": message.chars().take(256).collect::<String>(),
        }
    })
}

pub fn requests_focus(message: &Value) -> bool {
    message["version"] == PROTOCOL_VERSION
        && message["type"] == "candidate_batch"
        && message["focus_app"] == true
}

fn validate_hello(message: &Value) -> Result<(String, Value), (&'static str, &'static str)> {
    if message.get("version").and_then(Value::as_str) != Some(PROTOCOL_VERSION) {
        return Err(("unsupported_version", "unsupported browser capture protocol version"));
    }
    let request_id = message
        .get("request_id")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty() && s.len() <= MAX_REQUEST_ID_BYTES)
        .ok_or(("invalid_envelope", "request_id is required"))?;
    let origin = message
        .get("origin")
        .and_then(Value::as_object)
        .ok_or(("invalid_envelope", "origin must be an object"))?;
    let ext_origin = origin
        .get("extension_origin")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|s| !s.is_empty() && s.len() <= MAX_REQUEST_ID_BYTES)
        .ok_or(("invalid_envelope", "origin.extension_origin is required"))?;
    let page_origin = origin
        .get("page_origin")
        .and_then(Value::as_str)
        .unwrap_or("")
        .chars()
        .take(512)
        .collect::<String>();
    let mut caps: Vec<String> = message
        .get("capabilities")
        .and_then(Value::as_array)
        .map(|arr| {
            arr.iter()
                .filter_map(Value::as_str)
                .map(String::from)
                .collect()
        })
        .unwrap_or_default();
    caps.sort();
    caps.dedup();

    let mut normalized = message.clone();
    if let Some(obj) = normalized.as_object_mut() {
        obj.insert("request_id".into(), Value::String(request_id.to_string()));
        obj.insert(
            "origin".into(),
            json!({
                "extension_origin": ext_origin,
                "page_origin": page_origin,
            }),
        );
        obj.insert("capabilities".into(), json!(caps));
    }
    Ok((request_id.to_string(), normalized))
}

fn new_connection_id() -> String {
    let seq = CONN_SEQ.fetch_add(1, Ordering::Relaxed);
    let now = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or(0);
    format!("rs-bridge-{}-{now}-{seq}", std::process::id())
}

fn write_info_file(info_path: &Path, port: u16, token: &str) -> io::Result<()> {
    if let Some(parent) = info_path.parent() {
        fs::create_dir_all(parent)?;
    }
    let started_at = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0);
    let payload = json!({
        "version": PROTOCOL_VERSION,
        "host": "127.0.0.1",
        "port": port,
        "token": token,
        "pid": std::process::id(),
        "started_at": started_at,
        "owner": "rust_shell",
    });
    let bytes = serde_json::to_vec(&payload)
        .map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e))?;
    let tmp = info_path.with_extension("json.tmp");
    fs::write(&tmp, &bytes)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&tmp, fs::Permissions::from_mode(0o600));
    }
    fs::rename(&tmp, info_path)?;
    Ok(())
}

fn handle_client(stream: TcpStream, token: String, stop: Arc<AtomicBool>, forward: ForwardFn) {
    let _ = stream.set_nodelay(true);
    let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
    let Ok(write_clone) = stream.try_clone() else {
        return;
    };
    let mut reader = BufReader::new(stream);
    let mut writer = BufWriter::new(write_clone);

    let auth_bytes = match read_frame(&mut reader, MAX_AUTH_FRAME_BYTES) {
        Ok(Some(b)) => b,
        _ => return,
    };
    let supplied = serde_json::from_slice::<Value>(&auth_bytes)
        .ok()
        .and_then(|v| v.get("auth").and_then(Value::as_str).map(String::from))
        .unwrap_or_default();
    if !constant_time_eq(&supplied, &token) {
        let _ = write_frame(&mut writer, &json!({ "ok": false, "code": "unauthorized" }));
        return;
    }
    if write_frame(&mut writer, &json!({ "ok": true })).is_err() {
        return;
    }
    let _ = reader.get_ref().set_read_timeout(None);

    let conn_id = new_connection_id();
    let mut cached_hello: Option<Value> = None;
    let mut forwarded_once = false;

    while !stop.load(Ordering::Acquire) {
        let raw = match read_frame(&mut reader, MAX_FRAME_BYTES) {
            Ok(Some(b)) => b,
            Ok(None) | Err(_) => break,
        };
        let message: Value = match serde_json::from_slice::<Value>(&raw) {
            Ok(v) if v.is_object() => v,
            _ => {
                let _ = write_frame(
                    &mut writer,
                    &protocol_error(None, "invalid_json", "browser message must be an object"),
                );
                continue;
            }
        };
        let msg_type = message.get("type").and_then(Value::as_str).unwrap_or("");
        let response = if msg_type == "hello" {
            if cached_hello.is_some() {
                protocol_error(
                    Some(&message),
                    "invalid_state",
                    "handshake is only valid before connection readiness",
                )
            } else {
                match validate_hello(&message) {
                    Ok((req_id, normalized)) => {
                        cached_hello = Some(normalized);
                        json!({
                            "version": PROTOCOL_VERSION,
                            "type": "hello_ack",
                            "request_id": req_id,
                            "connection_id": conn_id,
                            "state": "ready",
                            "capabilities": CAPABILITIES,
                        })
                    }
                    Err((code, msg)) => protocol_error(Some(&message), code, msg),
                }
            }
        } else if cached_hello.is_none() {
            protocol_error(
                Some(&message),
                "handshake_required",
                "browser capture handshake is required",
            )
        } else {
            // An idle Python engine can restart while the browser port stays open.
            // Python consumes the hello only when creating a missing session.
            forwarded_once = true;
            match forward(&conn_id, cached_hello.as_ref(), Some(&message), false) {
                Ok(resp) => resp,
                Err(err) => {
                    eprintln!("[BrowserBridge] Forward to Python engine failed: {err}");
                    protocol_error(Some(&message), "engine_error", &err)
                }
            }
        };
        if write_frame(&mut writer, &response).is_err() {
            break;
        }
    }

    if forwarded_once {
        let _ = forward(&conn_id, None, None, true);
    }
}

impl RustBrowserBridge {
    pub fn start(data_dir: &Path, forward: ForwardFn) -> io::Result<Arc<Self>> {
        let listener = TcpListener::bind(("127.0.0.1", 0))?;
        let port = listener.local_addr()?.port();
        let token = mossdl_control_plane::control_plane::livewire::random_token().map_err(io::Error::other)?;
        let info_path = data_dir.join(BRIDGE_INFO_FILENAME);
        write_info_file(&info_path, port, &token)?;

        let stop = Arc::new(AtomicBool::new(false));
        let stop_loop = Arc::clone(&stop);
        let token_loop = token.clone();
        let handle = thread::Builder::new()
            .name("mossdl-rust-browser-bridge".into())
            .spawn(move || {
                for incoming in listener.incoming() {
                    if stop_loop.load(Ordering::Acquire) {
                        break;
                    }
                    let Ok(stream) = incoming else {
                        continue;
                    };
                    let t = token_loop.clone();
                    let s = Arc::clone(&stop_loop);
                    let f = Arc::clone(&forward);
                    let _ = thread::Builder::new()
                        .name("mossdl-rust-browser-bridge-client".into())
                        .spawn(move || handle_client(stream, t, s, f));
                }
            })?;

        Ok(Arc::new(Self {
            info_path,
            token,
            port,
            stop,
            accept_thread: Mutex::new(Some(handle)),
        }))
    }

    pub fn port(&self) -> u16 {
        self.port
    }

    pub fn shutdown(&self) {
        if self.stop.swap(true, Ordering::AcqRel) {
            return;
        }
        // Wake the blocking accept() call cleanly.
        let _ = TcpStream::connect_timeout(
            &([127, 0, 0, 1], self.port).into(),
            Duration::from_millis(100),
        );
        if let Ok(mut guard) = self.accept_thread.lock() {
            if let Some(handle) = guard.take() {
                let _ = handle.join();
            }
        }
        if let Ok(raw) = fs::read_to_string(&self.info_path) {
            if let Ok(val) = serde_json::from_str::<Value>(&raw) {
                if val.get("token").and_then(Value::as_str) == Some(self.token.as_str()) {
                    let _ = fs::remove_file(&self.info_path);
                }
            }
        }
    }
}

impl Drop for RustBrowserBridge {
    fn drop(&mut self) {
        self.shutdown();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_dir(label: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "mossdl-rust-bridge-test-{label}-{}",
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map(|d| d.as_nanos())
                .unwrap_or(0)
        ));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn only_explicit_capture_batches_request_focus() {
        let mut frame = json!({"version": PROTOCOL_VERSION, "type": "candidate_batch"});
        assert!(!requests_focus(&frame));
        frame["focus_app"] = json!("true");
        assert!(!requests_focus(&frame));
        frame["focus_app"] = json!(true);
        assert!(requests_focus(&frame));
        for kind in ["hello", "session_sync", "challenge_return", "status", "acknowledge"] {
            frame["type"] = json!(kind);
            assert!(!requests_focus(&frame));
        }
    }

    #[test]
    fn hello_answers_without_waking_forwarder_and_forwards_followups() {
        let dir = temp_dir("hello");
        let calls = Arc::new(AtomicU64::new(0));
        let calls_ref = Arc::clone(&calls);
        let forward: ForwardFn = Arc::new(move |conn_id, hello, msg, close| {
            calls_ref.fetch_add(1, Ordering::SeqCst);
            if close {
                return Ok(json!({"closed": true}));
            }
            assert!(hello.is_some(), "each call must be able to initialize a restarted engine");
            let req_id = msg.and_then(|m| m.get("request_id")).cloned().unwrap_or(Value::Null);
            Ok(json!({
                "version": PROTOCOL_VERSION,
                "type": "status_ack",
                "request_id": req_id,
                "connection_id": conn_id,
                "result": {"ok": true}
            }))
        });

        let bridge = RustBrowserBridge::start(&dir, forward).unwrap();
        let info: Value =
            serde_json::from_str(&fs::read_to_string(dir.join(BRIDGE_INFO_FILENAME)).unwrap())
                .unwrap();
        let port = info["port"].as_u64().unwrap() as u16;
        let token = info["token"].as_str().unwrap();

        let stream = TcpStream::connect(("127.0.0.1", port)).unwrap();
        let mut reader = BufReader::new(stream.try_clone().unwrap());
        let mut writer = BufWriter::new(stream);

        write_frame(&mut writer, &json!({"auth": token})).unwrap();
        let auth_ack: Value =
            serde_json::from_slice(&read_frame(&mut reader, 4096).unwrap().unwrap()).unwrap();
        assert_eq!(auth_ack["ok"], true);

        write_frame(
            &mut writer,
            &json!({
                "version": PROTOCOL_VERSION,
                "type": "hello",
                "request_id": "req-1",
                "origin": {"extension_origin": "moz-extension://abc", "page_origin": ""},
                "capabilities": []
            }),
        )
        .unwrap();
        let hello_ack: Value =
            serde_json::from_slice(&read_frame(&mut reader, MAX_FRAME_BYTES).unwrap().unwrap())
                .unwrap();
        assert_eq!(hello_ack["type"], "hello_ack");
        assert_eq!(hello_ack["state"], "ready");
        assert_eq!(calls.load(Ordering::SeqCst), 0, "hello must not wake Python");

        write_frame(
            &mut writer,
            &json!({
                "version": PROTOCOL_VERSION,
                "type": "status",
                "request_id": "req-2",
                "params": {}
            }),
        )
        .unwrap();
        let status_ack: Value =
            serde_json::from_slice(&read_frame(&mut reader, MAX_FRAME_BYTES).unwrap().unwrap())
                .unwrap();
        assert_eq!(status_ack["type"], "status_ack");
        assert_eq!(status_ack["result"]["ok"], true);
        assert_eq!(calls.load(Ordering::SeqCst), 1);

        write_frame(&mut writer, &json!({
            "version": PROTOCOL_VERSION, "type": "status", "request_id": "req-3"
        })).unwrap();
        let next: Value = serde_json::from_slice(
            &read_frame(&mut reader, MAX_FRAME_BYTES).unwrap().unwrap()
        ).unwrap();
        assert_eq!(next["request_id"], "req-3");
        assert_eq!(calls.load(Ordering::SeqCst), 2);

        drop(writer);
        drop(reader);
        bridge.shutdown();
        assert!(!dir.join(BRIDGE_INFO_FILENAME).exists());
        let _ = fs::remove_dir_all(&dir);
    }
}

//! Opt-in loopback `aria2` JSON-RPC 2.0 HTTP server (`127.0.0.1:6800/jsonrpc`).
//!
//! Disabled by default. Serves read-only status/discovery methods directly from
//! `RustTaskStore` without waking Python, enforcing constant-time `token:<secret>`
//! authentication, per-client failure rate limiting (`AuthLimiter`), and opt-in
//! browser CORS (`allow_origin_all` off by default).

use crate::control_plane::aria2_rpc::{self, AuthLimiter};
use crate::control_plane::store::RustTaskStore;
use serde_json::{json, Value};
use std::io::{Read, Write};
use std::net::{IpAddr, Ipv4Addr, SocketAddr, TcpListener, TcpStream};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;
use std::time::Duration;

pub const DEFAULT_ARIA2_HOST: &str = "127.0.0.1";
pub const DEFAULT_ARIA2_PORT: u16 = 6800;
const MAX_HTTP_BYTES: usize = 256 * 1024;

#[derive(Clone)]
pub struct Aria2Config {
    pub host: String,
    pub port: u16,
    pub secret: String,
    pub allow_origin_all: bool,
}

struct InnerState {
    running: bool,
    bound_port: u16,
    bound_addr: Option<SocketAddr>,
    host: String,
    allow_origin_all: bool,
    error: Option<String>,
    stop_flag: Option<Arc<AtomicBool>>,
    handle: Option<JoinHandle<()>>,
}

pub struct Aria2Server {
    db_path: PathBuf,
    limiter: Arc<AuthLimiter>,
    state: Mutex<InnerState>,
}

impl Aria2Server {
    pub fn new(db_path: PathBuf) -> Self {
        Self {
            db_path,
            limiter: Arc::new(AuthLimiter::default()),
            state: Mutex::new(InnerState {
                running: false,
                bound_port: 0,
                bound_addr: None,
                host: DEFAULT_ARIA2_HOST.to_string(),
                allow_origin_all: false,
                error: None,
                stop_flag: None,
                handle: None,
            }),
        }
    }

    pub fn status(&self) -> Value {
        let s = self.state.lock().unwrap_or_else(|p| p.into_inner());
        json!({
            "running": s.running,
            "host": s.host,
            "port": s.bound_port,
            "allow_origin_all": s.allow_origin_all,
            "error": s.error,
        })
    }

    pub fn start(&self, cfg: Aria2Config) -> Result<Value, String> {
        if cfg.secret.len() < 16 {
            return Err("aria2 RPC secret must be at least 16 characters".into());
        }
        let mut s = self.state.lock().unwrap_or_else(|p| p.into_inner());
        if s.running {
            return Ok(json!({
                "running": true,
                "host": s.host,
                "port": s.bound_port,
                "allow_origin_all": s.allow_origin_all,
                "error": Value::Null,
            }));
        }
        let bind_addr = format!("{}:{}", cfg.host, cfg.port);
        let listener = TcpListener::bind(&bind_addr).map_err(|e| {
            let msg = format!("failed to bind aria2 RPC on {bind_addr}: {e}");
            s.error = Some(msg.clone());
            msg
        })?;
        let local_addr = listener.local_addr().ok();
        let bound_port = local_addr.map(|a| a.port()).unwrap_or(cfg.port);

        let stop_flag = Arc::new(AtomicBool::new(false));
        let stop_clone = Arc::clone(&stop_flag);
        let db_path = self.db_path.clone();
        let limiter = Arc::clone(&self.limiter);
        let secret = cfg.secret.clone();
        let allow_origin_all = cfg.allow_origin_all;

        let handle = std::thread::Builder::new()
            .name("aria2-rpc-server".into())
            .spawn(move || {
                let mut cached_store: Option<RustTaskStore> = None;
                while !stop_clone.load(Ordering::Acquire) {
                    match listener.accept() {
                        Ok((stream, peer)) => {
                            if stop_clone.load(Ordering::Acquire) {
                                break;
                            }
                            let _ = handle_connection(
                                stream,
                                &peer.ip().to_string(),
                                &db_path,
                                &mut cached_store,
                                &secret,
                                allow_origin_all,
                                &limiter,
                            );
                        }
                        Err(err) if err.kind() == std::io::ErrorKind::Interrupted => continue,
                        Err(_) => break,
                    }
                }
            })
            .map_err(|e| format!("failed to spawn aria2 server thread: {e}"))?;

        s.running = true;
        s.host = cfg.host;
        s.bound_port = bound_port;
        s.bound_addr = local_addr;
        s.allow_origin_all = allow_origin_all;
        s.error = None;
        s.stop_flag = Some(stop_flag);
        s.handle = Some(handle);
        Ok(json!({
            "running": true,
            "host": s.host,
            "port": s.bound_port,
            "allow_origin_all": s.allow_origin_all,
            "error": Value::Null,
        }))
    }

    pub fn stop(&self) -> Value {
        let (flag, bound_addr, handle) = {
            let mut s = self.state.lock().unwrap_or_else(|p| p.into_inner());
            s.running = false;
            s.bound_port = 0;
            (s.stop_flag.take(), s.bound_addr.take(), s.handle.take())
        };
        if let Some(f) = flag {
            f.store(true, Ordering::Release);
        }
        if let Some(addr) = bound_addr {
            // Wake blocking `listener.accept()` immediately without polling.
            let wake_addr = if addr.ip().is_unspecified() {
                SocketAddr::new(IpAddr::V4(Ipv4Addr::LOCALHOST), addr.port())
            } else {
                addr
            };
            let _ = TcpStream::connect_timeout(&wake_addr, Duration::from_millis(200));
        }
        if let Some(h) = handle {
            let _ = h.join();
        }
        self.status()
    }
}

impl Drop for Aria2Server {
    fn drop(&mut self) {
        let _ = self.stop();
    }
}

fn handle_connection(
    mut stream: TcpStream,
    peer_ip: &str,
    db_path: &PathBuf,
    cached_store: &mut Option<RustTaskStore>,
    secret: &str,
    allow_origin_all: bool,
    limiter: &AuthLimiter,
) -> std::io::Result<()> {
    let _ = stream.set_nonblocking(false);
    let _ = stream.set_read_timeout(Some(Duration::from_secs(3)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(3)));

    let mut buf = vec![0u8; MAX_HTTP_BYTES];
    let mut total = 0usize;
    let header_end = loop {
        let n = stream.read(&mut buf[total..])?;
        if n == 0 {
            return Ok(());
        }
        total += n;
        if let Some(pos) = buf[..total].windows(4).position(|w| w == b"\r\n\r\n") {
            break pos + 4;
        }
        if total >= MAX_HTTP_BYTES {
            return write_http(&mut stream, "413 Payload Too Large", "{}", allow_origin_all);
        }
    };

    let header_str = String::from_utf8_lossy(&buf[..header_end]);
    let first_line = header_str.lines().next().unwrap_or("");
    let mut parts = first_line.split_whitespace();
    let verb = parts.next().unwrap_or("");
    let path = parts.next().unwrap_or("");

    if verb == "OPTIONS" {
        return write_http(&mut stream, "204 No Content", "", allow_origin_all);
    }
    if verb != "POST" || !path.starts_with("/jsonrpc") {
        return write_http(&mut stream, "404 Not Found", r#"{"error":"not found"}"#, allow_origin_all);
    }
    if limiter.is_blocked(peer_ip) {
        return write_http(&mut stream, "429 Too Many Requests", r#"{"error":"rate limited"}"#, allow_origin_all);
    }

    let content_len: usize = header_str
        .lines()
        .find_map(|line| {
            let (k, v) = line.split_once(':')?;
            k.trim().eq_ignore_ascii_case("content-length").then(|| v.trim().parse().ok()).flatten()
        })
        .unwrap_or(0);
    if header_end + content_len > MAX_HTTP_BYTES {
        return write_http(&mut stream, "413 Payload Too Large", "{}", allow_origin_all);
    }
    while total < header_end + content_len {
        let n = stream.read(&mut buf[total..header_end + content_len])?;
        if n == 0 {
            break;
        }
        total += n;
    }

    let body = &buf[header_end..total];
    let parsed: Value = match serde_json::from_slice(body) {
        Ok(v) => v,
        Err(_) => {
            let err = json!({"jsonrpc":"2.0","id":Value::Null,"error":{"code":-32700,"message":"Parse error"}});
            return write_http(&mut stream, "400 Bad Request", &err.to_string(), allow_origin_all);
        }
    };

    let tasks = if let Some(ref store) = cached_store {
        store.list_tasks().unwrap_or_default()
    } else if let Ok(store) = RustTaskStore::open(db_path) {
        match store.list_tasks() {
            Ok(list) => {
                *cached_store = Some(store);
                list
            }
            Err(_) => Vec::new(),
        }
    } else {
        Vec::new()
    };

    let (status_line, response_val) = match parsed {
        Value::Array(items) => {
            let mut results = Vec::with_capacity(items.len());
            for item in &items {
                results.push(dispatch_single(item, secret, &tasks, peer_ip, limiter));
            }
            ("200 OK", Value::Array(results))
        }
        single => {
            let resp = dispatch_single(&single, secret, &tasks, peer_ip, limiter);
            let unauthorized = resp.get("error").and_then(|e| e.get("message")).and_then(Value::as_str) == Some("Unauthorized");
            (if unauthorized { "400 Bad Request" } else { "200 OK" }, resp)
        }
    };

    write_http(&mut stream, status_line, &response_val.to_string(), allow_origin_all)
}

fn dispatch_single(
    req: &Value,
    secret: &str,
    tasks: &[Value],
    peer_ip: &str,
    limiter: &AuthLimiter,
) -> Value {
    let id = req.get("id").cloned().unwrap_or(Value::Null);
    let method = req.get("method").and_then(Value::as_str).unwrap_or("");
    let params: Vec<Value> = req
        .get("params")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();

    match aria2_rpc::dispatch_readonly(method, &params, secret, tasks) {
        Ok(Some(result)) => {
            limiter.clear(peer_ip);
            json!({ "jsonrpc": "2.0", "id": id, "result": result })
        }
        Ok(None) => {
            limiter.clear(peer_ip);
            json!({
                "jsonrpc": "2.0",
                "id": id,
                "error": { "code": -32601, "message": format!("mutating aria2 method '{method}' requires active desktop engine bridge") }
            })
        }
        Err(msg) => {
            if msg == "Unauthorized" {
                limiter.record_failure(peer_ip);
            }
            json!({ "jsonrpc": "2.0", "id": id, "error": { "code": 1, "message": msg } })
        }
    }
}

fn write_http(stream: &mut TcpStream, status: &str, body: &str, cors: bool) -> std::io::Result<()> {
    let cors_hdr = if cors {
        "Access-Control-Allow-Origin: *\r\nAccess-Control-Allow-Methods: POST, OPTIONS\r\nAccess-Control-Allow-Headers: Content-Type\r\n"
    } else {
        ""
    };
    let resp = format!(
        "HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\n{cors_hdr}Connection: close\r\n\r\n{body}",
        body.len()
    );
    stream.write_all(resp.as_bytes())?;
    stream.flush()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn post_jsonrpc(port: u16, body: &str) -> String {
        let mut s = TcpStream::connect(format!("127.0.0.1:{port}")).unwrap();
        let req = format!(
            "POST /jsonrpc HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
            body.len()
        );
        s.write_all(req.as_bytes()).unwrap();
        let mut out = String::new();
        s.read_to_string(&mut out).unwrap();
        out
    }

    #[test]
    fn aria2_http_server_enforces_token_and_serves_version_and_stats() {
        let tmp = std::env::temp_dir().join(format!("mossdl_aria2_srv_{}.sqlite3", std::process::id()));
        let server = Aria2Server::new(tmp);
        let secret = "super-secret-token-123456".to_string();
        let started = server
            .start(Aria2Config {
                host: DEFAULT_ARIA2_HOST.into(),
                port: 0,
                secret: secret.clone(),
                allow_origin_all: false,
            })
            .unwrap();
        let port = started["port"].as_u64().unwrap() as u16;
        assert!(port > 0);

        let bad = post_jsonrpc(port, r#"{"jsonrpc":"2.0","id":"1","method":"aria2.getVersion","params":["token:wrong"]}"#);
        assert!(bad.contains("Unauthorized"));

        let ok = post_jsonrpc(
            port,
            &format!(r#"{{"jsonrpc":"2.0","id":"2","method":"aria2.getVersion","params":["token:{secret}"]}}"#),
        );
        assert!(ok.contains("1.37.0"));
        assert!(ok.contains("MossDL"));

        let stopped = server.stop();
        assert_eq!(stopped["running"], false);
    }
}

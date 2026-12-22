//! Hardened local Click'N'Load (CNL / CNL2) HTTP listener on 127.0.0.1:9666.

use crate::cnl::crypto::{
    decrypt_cnl2, extract_safe_urls, parse_passwords, sanitize_http_url, sanitize_package_name,
    MAX_URLS_PER_BATCH,
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use socket2::{Domain, Protocol, Socket, Type};
use std::collections::{HashMap, VecDeque};
use std::io::ErrorKind;
use std::net::{IpAddr, SocketAddr};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use tokio::sync::{watch, Semaphore};

pub const DEFAULT_CNL_HOST: &str = "127.0.0.1";
pub const DEFAULT_CNL_PORT: u16 = 9666;
pub const MAX_BODY_BYTES: usize = 1024 * 1024;
pub const MAX_CONCURRENT_REQUESTS: usize = 8;
pub const SOCKET_TIMEOUT_SECS: u64 = 5;
pub const RATE_LIMIT_WINDOW_SECS: u64 = 60;
pub const RATE_LIMIT_MAX_POSTS: usize = 15;
pub const DEDUPE_TTL_SECS: u64 = 10;
const MAX_HEADER_BYTES: usize = 64 * 1024;
const CROSSDOMAIN_XML: &[u8] = b"<?xml version=\"1.0\"?>\r\n<!DOCTYPE cross-domain-policy SYSTEM \"http://www.macromedia.com/xml/dtds/cross-domain-policy.dtd\">\r\n<cross-domain-policy><allow-access-from domain=\"*\" /></cross-domain-policy>\r\n";

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CnlBatch {
    pub urls: Vec<String>,
    pub package: Option<String>,
    pub origin: Option<String>,
    pub source_url: Option<String>,
    pub referrer: Option<String>,
    pub passwords: Vec<String>,
    pub protocol: String,
    pub skipped_urls: usize,
}

struct OwnedRuntime {
    stop_tx: watch::Sender<bool>,
    join: std::thread::JoinHandle<()>,
}

struct ServerState {
    enabled: bool,
    running: bool,
    state: String,
    host: String,
    bound_port: u16,
    ipv6: bool,
    error: Option<String>,
    received_batches: u64,
    received_links: u64,
    post_times: VecDeque<Instant>,
    dedupe: HashMap<String, Instant>,
    shutdown_tx: Option<watch::Sender<bool>>,
    handles: Vec<tokio::task::JoinHandle<()>>,
    owned_rt: Option<OwnedRuntime>,
}

impl ServerState {
    fn status_json(&self) -> Value {
        json!({
            "enabled": self.enabled,
            "running": self.running,
            "state": self.state,
            "host": self.host,
            "port": self.bound_port,
            "ipv6": self.ipv6,
            "error": self.error,
            "received_batches": self.received_batches,
            "received_links": self.received_links,
        })
    }
}

struct ConnCtx {
    state: Arc<Mutex<ServerState>>,
    semaphore: Arc<Semaphore>,
    on_batch: Arc<dyn Fn(CnlBatch) + Send + Sync>,
    bound_port: u16,
}

pub struct CnlServer {
    host: String,
    port: u16,
    runtime_handle: Option<tokio::runtime::Handle>,
    state: Arc<Mutex<ServerState>>,
    semaphore: Arc<Semaphore>,
    on_batch: Arc<dyn Fn(CnlBatch) + Send + Sync>,
}

impl CnlServer {
    pub fn new(
        host: impl Into<String>,
        port: u16,
        on_batch: Arc<dyn Fn(CnlBatch) + Send + Sync>,
    ) -> Self {
        Self::new_with_runtime(host, port, on_batch, None)
    }

    pub fn new_with_runtime(
        host: impl Into<String>,
        port: u16,
        on_batch: Arc<dyn Fn(CnlBatch) + Send + Sync>,
        runtime_handle: Option<tokio::runtime::Handle>,
    ) -> Self {
        let host = host.into();
        let state = ServerState {
            enabled: false,
            running: false,
            state: "stopped".to_string(),
            host: host.clone(),
            bound_port: port,
            ipv6: false,
            error: None,
            received_batches: 0,
            received_links: 0,
            post_times: VecDeque::new(),
            dedupe: HashMap::new(),
            shutdown_tx: None,
            handles: Vec::new(),
            owned_rt: None,
        };
        Self {
            host,
            port,
            runtime_handle,
            state: Arc::new(Mutex::new(state)),
            semaphore: Arc::new(Semaphore::new(MAX_CONCURRENT_REQUESTS)),
            on_batch,
        }
    }

    pub fn bound_port(&self) -> u16 {
        self.state.lock().unwrap_or_else(|e| e.into_inner()).bound_port
    }

    pub fn status(&self) -> Value {
        self.state.lock().unwrap_or_else(|e| e.into_inner()).status_json()
    }

    pub fn start(&self) -> Value {
        let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
        st.enabled = true;
        if st.running {
            return st.status_json();
        }
        let ip: IpAddr = match self.host.parse() {
            Ok(ip) => ip,
            Err(e) => {
                st.running = false;
                st.state = "error".to_string();
                st.error = Some(e.to_string());
                return st.status_json();
            }
        };
        let v4_std = match bind_exclusive_listener(SocketAddr::new(ip, self.port)) {
            Ok(l) => l,
            Err(err) => {
                let in_use = err.kind() == ErrorKind::AddrInUse || err.raw_os_error() == Some(10048);
                st.running = false;
                st.state = if in_use { "port_in_use" } else { "error" }.to_string();
                st.error = Some(if in_use {
                    format!("Port {} is already in use (another downloader may be listening)", self.port)
                } else {
                    err.to_string()
                });
                return st.status_json();
            }
        };
        let bound_port = v4_std.local_addr().map(|a| a.port()).unwrap_or(self.port);
        let mut listeners = vec![v4_std];
        st.ipv6 = false;
        if self.host == "127.0.0.1" && self.port != 0 {
            if let Ok(v6_std) = bind_exclusive_listener(SocketAddr::new("::1".parse().unwrap(), bound_port)) {
                listeners.push(v6_std);
                st.ipv6 = true;
            }
        }
        let (handle, owned_rt) = if let Some(h) = self.runtime_handle.clone() {
            (h, None)
        } else if let Ok(h) = tokio::runtime::Handle::try_current() {
            (h, None)
        } else {
            let (ready_tx, ready_rx) = std::sync::mpsc::sync_channel(1);
            let (rt_stop_tx, mut rt_stop_rx) = watch::channel(false);
            let join = std::thread::Builder::new()
                .name("cnl-runtime".into())
                .spawn(move || {
                    let rt = tokio::runtime::Builder::new_current_thread()
                        .enable_all()
                        .build()
                        .expect("cnl tokio runtime");
                    let _ = ready_tx.send(rt.handle().clone());
                    rt.block_on(async move {
                        let _ = rt_stop_rx.changed().await;
                    });
                })
                .expect("cnl runtime thread");
            let h = ready_rx.recv().expect("cnl runtime handle");
            (h, Some(OwnedRuntime { stop_tx: rt_stop_tx, join }))
        };
        let (shutdown_tx, shutdown_rx) = watch::channel(false);
        let ctx = Arc::new(ConnCtx {
            state: Arc::clone(&self.state),
            semaphore: Arc::clone(&self.semaphore),
            on_batch: Arc::clone(&self.on_batch),
            bound_port,
        });
        let mut handles = Vec::with_capacity(listeners.len());
        let _guard = handle.enter();
        for std_l in listeners {
            if let Ok(listener) = TcpListener::from_std(std_l) {
                let rx = shutdown_rx.clone();
                let c = Arc::clone(&ctx);
                handles.push(handle.spawn(accept_loop(listener, rx, c)));
            }
        }
        st.bound_port = bound_port;
        st.running = true;
        st.state = "listening".to_string();
        st.error = None;
        st.shutdown_tx = Some(shutdown_tx);
        st.handles = handles;
        st.owned_rt = owned_rt;
        st.status_json()
    }

    pub fn stop(&self) {
        let (tx, handles, owned_rt) = {
            let mut st = self.state.lock().unwrap_or_else(|e| e.into_inner());
            st.enabled = false;
            st.running = false;
            st.ipv6 = false;
            st.state = "stopped".to_string();
            st.error = None;
            (st.shutdown_tx.take(), std::mem::take(&mut st.handles), st.owned_rt.take())
        };
        if let Some(tx) = tx {
            let _ = tx.send(true);
        }
        let had_handles = !handles.is_empty();
        for h in handles {
            h.abort();
        }
        if let Some(rt) = owned_rt {
            let _ = rt.stop_tx.send(true);
            let _ = rt.join.join();
        } else if had_handles {
            std::thread::sleep(std::time::Duration::from_millis(30));
        }
    }
}

impl Drop for CnlServer {
    fn drop(&mut self) {
        self.stop();
    }
}

fn bind_exclusive_listener(addr: SocketAddr) -> std::io::Result<std::net::TcpListener> {
    let domain = if addr.is_ipv6() { Domain::IPV6 } else { Domain::IPV4 };
    let socket = Socket::new(domain, Type::STREAM, Some(Protocol::TCP))?;
    #[cfg(windows)]
    {
        use std::os::windows::io::AsRawSocket;
        extern "system" {
            fn setsockopt(s: usize, level: i32, optname: i32, optval: *const u8, optlen: i32) -> i32;
        }
        const SOL_SOCKET: i32 = 0xFFFF;
        const SO_EXCLUSIVEADDRUSE: i32 = !0x0004;
        let val: i32 = 1;
        unsafe {
            setsockopt(
                socket.as_raw_socket() as usize,
                SOL_SOCKET,
                SO_EXCLUSIVEADDRUSE,
                &val as *const i32 as *const u8,
                std::mem::size_of::<i32>() as i32,
            );
        }
    }
    #[cfg(not(windows))]
    {
        socket.set_reuse_address(true)?;
    }
    if addr.is_ipv6() {
        socket.set_only_v6(true)?;
    }
    socket.bind(&addr.into())?;
    socket.listen(128)?;
    socket.set_nonblocking(true)?;
    Ok(socket.into())
}

async fn accept_loop(listener: TcpListener, mut shutdown: watch::Receiver<bool>, ctx: Arc<ConnCtx>) {
    loop {
        tokio::select! {
            _ = shutdown.changed() => break,
            res = listener.accept() => {
                if let Ok((stream, _)) = res {
                    let c = Arc::clone(&ctx);
                    tokio::spawn(async move { handle_connection(stream, c).await; });
                }
            }
        }
    }
}

async fn write_response(stream: &mut TcpStream, status: u16, origin: &str, ctype: &str, body: &[u8]) {
    let reason = match status {
        200 => "OK", 204 => "No Content", 400 => "Bad Request", 403 => "Forbidden",
        404 => "Not Found", 405 => "Method Not Allowed", 411 => "Length Required",
        413 => "Payload Too Large", 429 => "Too Many Requests", 500 => "Internal Server Error",
        501 => "Not Implemented", 503 => "Service Unavailable", _ => "OK",
    };
    let allow_origin = if origin.is_empty() { "*" } else { origin };
    let head = format!(
        "HTTP/1.1 {status} {reason}\r\n\
         Access-Control-Allow-Origin: {allow_origin}\r\n\
         Access-Control-Allow-Methods: GET, POST, OPTIONS\r\n\
         Access-Control-Allow-Headers: Content-Type, X-Requested-With\r\n\
         Access-Control-Allow-Private-Network: true\r\n\
         Access-Control-Max-Age: 600\r\n\
         Cross-Origin-Resource-Policy: cross-origin\r\n\
         Vary: Origin, Access-Control-Request-Private-Network\r\n\
         X-Content-Type-Options: nosniff\r\n\
         Connection: close\r\n\
         Content-Type: {ctype}\r\n\
         Content-Length: {}\r\n\r\n",
        body.len()
    );
    let _ = stream.write_all(head.as_bytes()).await;
    if !body.is_empty() {
        let _ = stream.write_all(body).await;
    }
    let _ = stream.shutdown().await;
}

async fn handle_connection(mut stream: TcpStream, ctx: Arc<ConnCtx>) {
    // Before reading anything, so connections that never finish a request are limited too.
    let Ok(_permit) = Arc::clone(&ctx.semaphore).try_acquire_owned() else {
        write_response(&mut stream, 503, "", "text/plain; charset=utf-8", b"busy\r\n").await;
        return;
    };
    let deadline = Instant::now() + Duration::from_secs(SOCKET_TIMEOUT_SECS);
    let mut buf = Vec::with_capacity(4096);
    let mut chunk = [0u8; 4096];
    let header_end = loop {
        if let Some(pos) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
            break pos;
        }
        if buf.len() >= MAX_HEADER_BYTES {
            write_response(&mut stream, 400, "", "text/plain; charset=utf-8", b"bad request\r\n").await;
            return;
        }
        let rem = deadline.saturating_duration_since(Instant::now());
        match tokio::time::timeout(rem, stream.read(&mut chunk)).await {
            Ok(Ok(0)) | Err(_) | Ok(Err(_)) => return,
            Ok(Ok(n)) => buf.extend_from_slice(&chunk[..n]),
        }
    };
    let head_str = String::from_utf8_lossy(&buf[..header_end]);
    let mut lines = head_str.split("\r\n");
    let req_line = lines.next().unwrap_or("");
    let mut parts = req_line.split_whitespace();
    let (Some(method), Some(target)) = (parts.next(), parts.next()) else { return; };
    let mut headers: Vec<(String, String)> = Vec::new();
    for line in lines {
        if let Some((k, v)) = line.split_once(':') {
            headers.push((k.trim().to_ascii_lowercase(), v.trim().to_string()));
        }
    }
    let get_hdr = |name: &str| headers.iter().find(|(k, _)| k == name).map(|(_, v)| v.as_str()).unwrap_or("");
    let origin = get_hdr("origin").to_string();
    let txt = "text/plain; charset=utf-8";

    let hosts: Vec<&str> = headers.iter().filter(|(k, _)| k == "host").map(|(_, v)| v.as_str()).collect();
    let p = ctx.bound_port;
    let host_ok = hosts.len() == 1 && matches!(
        hosts[0].trim().to_ascii_lowercase().as_str(),
        h if h == format!("127.0.0.1:{p}") || h == format!("localhost:{p}") || h == format!("[::1]:{p}")
    );
    if !host_ok {
        write_response(&mut stream, 403, &origin, txt, b"forbidden\r\n").await;
        return;
    }

    let path = target.split('?').next().unwrap_or(target).to_ascii_lowercase();
    match method {
        "OPTIONS" => write_response(&mut stream, 204, &origin, txt, b"").await,
        "GET" => match path.as_str() {
            "/jdcheck.js" => write_response(&mut stream, 200, &origin, "application/javascript; charset=utf-8", b"jdownloader=true;\r\nvar version='43307';\r\n").await,
            "/jdcheckjson" => write_response(&mut stream, 200, &origin, "application/json; charset=utf-8", br#"{"version":"43307","deviceId":"mossdl","name":"MossDL"}"#).await,
            "/crossdomain.xml" => write_response(&mut stream, 200, &origin, "application/xml; charset=utf-8", CROSSDOMAIN_XML).await,
            "/flash" | "/flash/" => write_response(&mut stream, 200, &origin, txt, b"JDownloader\r\n").await,
            "/favicon.ico" => write_response(&mut stream, 204, &origin, txt, b"").await,
            p if p.starts_with("/flash/add") => write_response(&mut stream, 405, &origin, txt, b"method not allowed\r\n").await,
            _ => write_response(&mut stream, 404, &origin, txt, b"not found\r\n").await,
        },
        "POST" => {
            if path == "/flash" || path == "/flash/" {
                write_response(&mut stream, 200, &origin, txt, b"JDownloader\r\n").await;
                return;
            }
            if path == "/flash/addcrypted" {
                write_response(&mut stream, 501, &origin, txt, b"failed unsupported\r\n").await;
                return;
            }
            if path != "/flash/add" && path != "/flash/addcrypted2" {
                write_response(&mut stream, 404, &origin, txt, b"not found\r\n").await;
                return;
            }
            if !check_rate_limit(&ctx.state) {
                // Drain a small already-sent body so closing with unread bytes
                // sends a clean FIN instead of TCP RST on macOS/BSD loopback.
                let expected = get_hdr("content-length")
                    .parse::<usize>()
                    .unwrap_or(0)
                    .min(64 * 1024);
                let mut received = buf.len().saturating_sub(header_end + 4);
                while received < expected {
                    match tokio::time::timeout(
                        Duration::from_millis(100),
                        stream.read(&mut chunk),
                    )
                    .await
                    {
                        Ok(Ok(n)) if n > 0 => received += n,
                        _ => break,
                    }
                }
                write_response(&mut stream, 429, &origin, txt, b"rate limited\r\n").await;
                return;
            }
            if !get_hdr("transfer-encoding").is_empty() {
                write_response(&mut stream, 411, &origin, txt, b"length required\r\n").await;
                return;
            }
            let Ok(content_len) = get_hdr("content-length").parse::<usize>() else {
                write_response(&mut stream, 411, &origin, txt, b"length required\r\n").await;
                return;
            };
            if content_len > MAX_BODY_BYTES {
                write_response(&mut stream, 413, &origin, txt, b"payload too large\r\n").await;
                return;
            }
            let mut body = buf[header_end + 4..].to_vec();
            while body.len() < content_len {
                let rem = deadline.saturating_duration_since(Instant::now());
                let need = (content_len - body.len()).min(chunk.len());
                match tokio::time::timeout(rem, stream.read(&mut chunk[..need])).await {
                    Ok(Ok(0)) | Err(_) | Ok(Err(_)) => break,
                    Ok(Ok(n)) => body.extend_from_slice(&chunk[..n]),
                }
            }
            body.truncate(content_len);
            let fields = parse_form_fields(get_hdr("content-type"), &body);
            let first = |k: &str| fields.get(k).and_then(|v| v.first()).map(String::as_str).unwrap_or("");
            let protocol = if path == "/flash/addcrypted2" { "cnl2" } else { "cnl1" };
            let raw_text = if protocol == "cnl2" {
                let jk = Some(first("jk")).filter(|s| !s.is_empty());
                let k = Some(first("k")).filter(|s| !s.is_empty());
                match decrypt_cnl2(first("crypted"), jk, k) {
                    Ok(t) => t,
                    Err(_) => {
                        write_response(&mut stream, 400, &origin, txt, b"failed\r\n").await;
                        return;
                    }
                }
            } else {
                first("urls").to_string()
            };
            let (urls, skipped_urls) = extract_safe_urls(&raw_text, MAX_URLS_PER_BATCH);
            if urls.is_empty() {
                write_response(&mut stream, 400, &origin, txt, b"failed no valid urls\r\n").await;
                return;
            }
            let package = sanitize_package_name(Some(first("package")));
            let hdr_origin = sanitize_http_url(Some(&origin))
                .or_else(|| sanitize_http_url(Some(get_hdr("referer"))));
            let source_url = sanitize_http_url(Some(first("source")))
                .or_else(|| sanitize_http_url(Some(first("referer"))));
            let referrer = source_url.clone().or_else(|| hdr_origin.clone());
            let mut pw_raw = fields.get("passwords").cloned().unwrap_or_default();
            if let Some(extra) = fields.get("passwords[]") {
                pw_raw.extend(extra.iter().cloned());
            }
            let passwords = parse_passwords(&pw_raw);
            let mut sorted_urls = urls.clone();
            sorted_urls.sort();
            let dedupe_input = format!(
                "{}\0{}\0{}",
                hdr_origin.as_deref().unwrap_or(""),
                package.as_deref().unwrap_or(""),
                sorted_urls.join("\n")
            );
            let dedupe_key = format!("{:x}", Sha256::digest(dedupe_input.as_bytes()));
            if is_duplicate(&ctx.state, dedupe_key) {
                write_response(&mut stream, 200, &origin, txt, b"success\r\n").await;
                return;
            }
            let link_count = urls.len() as u64;
            let batch = CnlBatch {
                urls,
                package,
                origin: hdr_origin,
                source_url,
                referrer,
                passwords,
                protocol: protocol.to_string(),
                skipped_urls,
            };
            (ctx.on_batch)(batch);
            {
                let mut st = ctx.state.lock().unwrap_or_else(|e| e.into_inner());
                st.received_batches += 1;
                st.received_links += link_count;
            }
            write_response(&mut stream, 200, &origin, txt, b"success\r\n").await;
        }
        _ => write_response(&mut stream, 405, &origin, txt, b"method not allowed\r\n").await,
    }
}

fn check_rate_limit(state: &Mutex<ServerState>) -> bool {
    let now = Instant::now();
    let window = Duration::from_secs(RATE_LIMIT_WINDOW_SECS);
    let mut st = state.lock().unwrap_or_else(|e| e.into_inner());
    while let Some(&front) = st.post_times.front() {
        if now.duration_since(front) > window {
            st.post_times.pop_front();
        } else {
            break;
        }
    }
    if st.post_times.len() >= RATE_LIMIT_MAX_POSTS {
        return false;
    }
    st.post_times.push_back(now);
    true
}

fn is_duplicate(state: &Mutex<ServerState>, key: String) -> bool {
    let now = Instant::now();
    let ttl = Duration::from_secs(DEDUPE_TTL_SECS);
    let mut st = state.lock().unwrap_or_else(|e| e.into_inner());
    st.dedupe.retain(|_, ts| now.duration_since(*ts) <= ttl);
    if st.dedupe.contains_key(&key) {
        return true;
    }
    st.dedupe.insert(key, now);
    false
}

pub(crate) fn parse_form_fields(content_type: &str, body: &[u8]) -> HashMap<String, Vec<String>> {
    let mut fields: HashMap<String, Vec<String>> = HashMap::new();
    let ctype = content_type.split(';').next().unwrap_or("").trim().to_ascii_lowercase();
    if ctype == "multipart/form-data" {
        if let Some(boundary) = content_type.split(';').skip(1).find_map(|p| {
            let (k, v) = p.trim().split_once('=')?;
            k.trim().eq_ignore_ascii_case("boundary").then(|| v.trim().trim_matches('"'))
        }) {
            let delim = format!("--{boundary}");
            let raw = String::from_utf8_lossy(body);
            for part in raw.split(&delim).skip(1) {
                if part.starts_with("--") { break; }
                let part = part.strip_prefix("\r\n").or_else(|| part.strip_prefix('\n')).unwrap_or(part);
                let Some((hdrs, val)) = part.split_once("\r\n\r\n").or_else(|| part.split_once("\n\n")) else { continue; };
                let name = hdrs.lines().find_map(|line| {
                    let (k, v) = line.split_once(':')?;
                    if !k.trim().eq_ignore_ascii_case("content-disposition") { return None; }
                    v.split(';').find_map(|param| {
                        let (pk, pv) = param.trim().split_once('=')?;
                        pk.trim().eq_ignore_ascii_case("name").then(|| pv.trim().trim_matches('"').to_string())
                    })
                });
                if let Some(name) = name {
                    let trimmed = val.strip_suffix("\r\n").or_else(|| val.strip_suffix('\n')).unwrap_or(val);
                    fields.entry(name).or_default().push(trimmed.to_string());
                }
            }
            return fields;
        }
    }
    for (k, v) in url::form_urlencoded::parse(body) {
        fields.entry(k.into_owned()).or_default().push(v.into_owned());
    }
    fields
}

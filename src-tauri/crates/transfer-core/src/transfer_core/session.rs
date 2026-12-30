//! Long-lived session plumbing: one process serving many transfers.
//!
//! The core used to be spawned once per file. A fifty-file package meant fifty
//! process launches and fifty cold connection pools, and nothing could be
//! shared or governed across them. A session keeps the process alive so
//! transfers reuse connections to the same host, and so pausing can ask a
//! transfer to stop rather than killing it mid-write.

use reqwest::Client;
use std::collections::HashMap;
use std::io::{self, Write};
use std::sync::atomic::{AtomicU8, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, Instant};

pub const PAUSING: u8 = 1;
pub const CANCELING: u8 = 2;

/// Error messages the engine matches on to tell intent from failure.
pub const PAUSED_MESSAGE: &str = "transfer paused by request";
pub const CANCELED_MESSAGE: &str = "transfer canceled by request";

/// A transfer's stop switch, checked wherever a worker is about to do more work.
#[derive(Debug, Default)]
pub struct TransferControl {
    state: AtomicU8,
    changed: tokio::sync::Notify,
}

impl TransferControl {
    pub fn pause(&self) {
        let _ = self.state.compare_exchange(0, PAUSING, Ordering::AcqRel, Ordering::Acquire);
        self.changed.notify_waiters();
    }

    pub fn cancel(&self) {
        self.state.store(CANCELING, Ordering::Release);
        self.changed.notify_waiters();
    }

    /// `Err` once the engine has asked this transfer to stop.
    ///
    /// Workers propagate it like any other failure, which unwinds the retry
    /// loops and lets the writer finish what it already accepted -- the part
    /// file stays consistent, so a paused transfer resumes instead of
    /// restarting.
    pub fn check(&self) -> Result<(), String> {
        match self.state.load(Ordering::Acquire) {
            PAUSING => Err(PAUSED_MESSAGE.to_string()),
            CANCELING => Err(CANCELED_MESSAGE.to_string()),
            _ => Ok(()),
        }
    }

    pub async fn stopped(&self) -> String {
        let changed = self.changed.notified();
        if let Err(reason) = self.check() {
            return reason;
        }
        changed.await;
        self.check().expect_err("stop notification follows state change")
    }
}

/// Serializes writes so concurrent transfers cannot interleave a line.
fn stdout_lock() -> &'static Mutex<()> {
    static LOCK: OnceLock<Mutex<()>> = OnceLock::new();
    LOCK.get_or_init(|| Mutex::new(()))
}

pub fn emit(payload: &serde_json::Value) {
    emit_serializable(payload);
}

pub fn emit_serializable<T: serde::Serialize + ?Sized>(payload: &T) {
    let _guard = stdout_lock().lock().unwrap_or_else(|poisoned| poisoned.into_inner());
    let mut out = io::stdout().lock();
    let _ = serde_json::to_writer(&mut out, payload);
    let _ = out.write_all(b"\n");
    let _ = out.flush();
}

/// Clients, one per distinct route.
///
/// reqwest fixes a proxy per client, so transfers sharing a route share a
/// connection pool and transfers on different routes stay properly separated.
/// Multi-range clients stay HTTP/1.1-only so parallel byte ranges each get
/// their own TCP congestion window; small single-stream HTTPS files can share
/// an HTTP/2 ALPN client to multiplex over one TLS handshake.
#[derive(Default)]
pub struct ClientPool {
    clients: Mutex<HashMap<Option<String>, (Client, Instant)>>,
    h2_clients: Mutex<HashMap<Option<String>, (Client, Instant)>>,
}

impl ClientPool {
    pub fn get(&self, proxy: Option<&str>) -> Result<Client, String> {
        let key = proxy.map(str::to_string);
        if let Some((client, last_used)) = self
            .clients
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .get_mut(&key)
        {
            *last_used = Instant::now();
            return Ok(client.clone());
        }
        let client = build_client(proxy)?;
        self.clients
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .insert(key, (client.clone(), Instant::now()));
        Ok(client)
    }

    pub fn get_h2(&self, proxy: Option<&str>) -> Result<Client, String> {
        let key = proxy.map(str::to_string);
        if let Some((client, last_used)) = self
            .h2_clients
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .get_mut(&key)
        {
            *last_used = Instant::now();
            return Ok(client.clone());
        }
        let client = build_client_inner(proxy, true)?;
        self.h2_clients
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .insert(key, (client.clone(), Instant::now()));
        Ok(client)
    }

    /// Drop idle proxy-keyed HTTP/1.1 clients and idle HTTP/2 clients while
    /// keeping the default direct HTTP/1.1 client warm for instant starts.
    pub fn prune_idle(&self, max_idle: Duration) -> usize {
        let now = Instant::now();
        let mut removed = 0usize;
        let mut clients = self.clients.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        let before = clients.len();
        clients.retain(|key, (_, last_used)| key.is_none() || now.duration_since(*last_used) < max_idle);
        removed += before.saturating_sub(clients.len());
        drop(clients);

        let mut h2 = self.h2_clients.lock().unwrap_or_else(|poisoned| poisoned.into_inner());
        let before = h2.len();
        h2.retain(|_, (_, last_used)| now.duration_since(*last_used) < max_idle);
        removed += before.saturating_sub(h2.len());
        removed
    }
}

pub fn build_client(proxy: Option<&str>) -> Result<Client, String> {
    build_client_inner(proxy, false)
}

/// Build a direct (non-proxied) client bound to a specific IP family for
/// no-auth 401 fallback on IP-bound signed links (e.g., iCloud Drive shares).
/// Refuses to run when a proxy is configured so VPN/proxy routes never leak.
pub fn build_direct_ip_family_client(ipv6: bool) -> Result<Client, String> {
    let local_ip: std::net::IpAddr = if ipv6 {
        std::net::IpAddr::V6(std::net::Ipv6Addr::UNSPECIFIED)
    } else {
        std::net::IpAddr::V4(std::net::Ipv4Addr::UNSPECIFIED)
    };
    Client::builder()
        .user_agent("transfer-manager-rust-core/0.1")
        .http1_only()
        .tcp_nodelay(true)
        .local_address(local_ip)
        .connect_timeout(Duration::from_secs(10))
        .read_timeout(Duration::from_secs(30))
        .build()
        .map_err(|error| error.to_string())
}

fn normalize_proxy_url(endpoint: &str) -> std::borrow::Cow<'_, str> {
    if endpoint.len() >= 9 && endpoint[..9].eq_ignore_ascii_case("socks5://") {
        std::borrow::Cow::Owned(format!("socks5h://{}", &endpoint[9..]))
    } else {
        std::borrow::Cow::Borrowed(endpoint)
    }
}

fn build_client_inner(proxy: Option<&str>, allow_h2: bool) -> Result<Client, String> {
    let mut builder = Client::builder()
        .user_agent("transfer-manager-rust-core/0.1")
        .tcp_nodelay(true)
        .pool_max_idle_per_host(64)
        .pool_idle_timeout(Duration::from_secs(90))
        .tcp_keepalive(Duration::from_secs(30))
        .connect_timeout(Duration::from_secs(15))
        .read_timeout(Duration::from_secs(60));
    if allow_h2 {
        builder = builder
            .http2_adaptive_window(true)
            .http2_initial_stream_window_size(Some(2 * 1024 * 1024))
            .http2_initial_connection_window_size(Some(8 * 1024 * 1024));
    } else {
        builder = builder.http1_only();
    }
    if let Some(endpoint) = proxy.map(str::trim).filter(|value| !value.is_empty()) {
        // Always route DNS through SOCKS5 proxies (socks5h://) to prevent ISP
        // DNS leaks and allow .onion destinations.
        let normalized = normalize_proxy_url(endpoint);
        // no_proxy is deliberately not honoured: the route profile is an
        // explicit user choice, so leaking around it would defeat the point.
        let proxy = reqwest::Proxy::all(normalized.as_ref())
            .map_err(|error| format!("route proxy {endpoint} is unusable: {error}"))?;
        builder = builder.proxy(proxy);
    } else {
        // Direct routes use family-interleaving cached DNS + hyper's native
        // Happy Eyeballs connect racing (keeps the winning socket).
        // Proxied / WireGuard SOCKS routes keep DNS resolution on the proxy side.
        builder = builder.dns_resolver(Arc::new(super::dns::HappyEyeballsResolver::default()));
    }
    builder.build().map_err(|error| error.to_string())
}

/// The transfers currently in flight, so pause and cancel can find them.
#[derive(Default)]
pub struct Registry {
    entries: Mutex<HashMap<String, Arc<TransferControl>>>,
}

impl Registry {
    pub fn register(&self, transfer_id: &str) -> Arc<TransferControl> {
        let control = Arc::new(TransferControl::default());
        self.entries
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .insert(transfer_id.to_string(), control.clone());
        control
    }

    pub fn forget(&self, transfer_id: &str) {
        self.entries
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .remove(transfer_id);
    }

    /// Ask a transfer to stop. False when it already finished.
    pub fn stop(&self, transfer_id: &str, cancel: bool) -> bool {
        match self
            .entries
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .get(transfer_id)
        {
            Some(control) => {
                if cancel {
                    control.cancel();
                } else {
                    control.pause();
                }
                true
            }
            None => false,
        }
    }

    /// Ask every transfer currently in flight to pause cleanly so partial state
    /// is flushed and file handles are closed before process exit.
    pub fn pause_all(&self) -> usize {
        let controls: Vec<Arc<TransferControl>> = self
            .entries
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .values()
            .cloned()
            .collect();
        for control in &controls {
            control.pause();
        }
        controls.len()
    }

    #[cfg(test)]
    pub fn len(&self) -> usize {
        self.entries
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .len()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_fresh_control_is_running() {
        assert!(TransferControl::default().check().is_ok());
    }

    #[test]
    fn pause_and_cancel_are_distinguishable() {
        let control = TransferControl::default();
        control.pause();
        assert_eq!(control.check().unwrap_err(), PAUSED_MESSAGE);

        let control = TransferControl::default();
        control.cancel();
        assert_eq!(control.check().unwrap_err(), CANCELED_MESSAGE);
    }

    #[test]
    fn registry_tracks_and_forgets_transfers() {
        let registry = Registry::default();
        let control = registry.register("task-1");
        assert_eq!(registry.len(), 1);
        assert!(registry.stop("task-1", false));
        assert_eq!(control.check().unwrap_err(), PAUSED_MESSAGE);

        registry.forget("task-1");
        assert_eq!(registry.len(), 0);
        assert!(!registry.stop("task-1", false), "a finished transfer cannot be stopped");
    }

    #[test]
    fn registry_pause_all_pauses_every_active_transfer() {
        let registry = Registry::default();
        let c1 = registry.register("t1");
        let c2 = registry.register("t2");
        assert_eq!(registry.pause_all(), 2);
        assert_eq!(c1.check().unwrap_err(), PAUSED_MESSAGE);
        assert_eq!(c2.check().unwrap_err(), PAUSED_MESSAGE);
    }

    #[test]
    fn clients_are_reused_per_route() {
        let pool = ClientPool::default();
        pool.get(None).expect("direct client");
        pool.get(None).expect("direct client again");
        pool.get(Some("socks5h://127.0.0.1:1080")).expect("proxied client");
        assert_eq!(
            pool.clients.lock().unwrap().len(),
            2,
            "one client per distinct route, shared across transfers"
        );
    }

    #[test]
    fn an_unusable_proxy_is_an_error_not_a_direct_client() {
        assert!(build_client(Some("http://")).is_err());
    }

    /// archive.org sends the name back as it is, brackets included; tower-http 0.6.8 then returned the 302 itself.
    #[tokio::test]
    async fn a_redirect_with_brackets_in_the_name_is_followed() {
        use tokio::io::{AsyncReadExt, AsyncWriteExt};
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let server = tokio::spawn(async move {
            while let Ok((mut socket, _)) = listener.accept().await {
                let mut buf = [0u8; 2048];
                let n = socket.read(&mut buf).await.unwrap_or(0);
                let answer = if buf[..n].starts_with(b"GET /download/") {
                    format!("HTTP/1.1 302 Found\r\nLocation: http://{addr}/items/Film [x264]-[YTS.LT].mp4\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                } else {
                    "HTTP/1.1 200 OK\r\nContent-Length: 4\r\nConnection: close\r\n\r\nfile".to_string()
                };
                let _ = socket.write_all(answer.as_bytes()).await;
            }
        });
        let client = build_client(None).unwrap();
        let answer = client.get(format!("http://{addr}/download/Film-[YTS.LT].mp4")).send().await.unwrap();
        assert_eq!(answer.status(), 200);
        assert_eq!(answer.text().await.unwrap(), "file");
        server.abort();
    }
}

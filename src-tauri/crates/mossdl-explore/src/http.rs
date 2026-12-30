//! Route-aware HTTP client trait (`ExploreHttpClient`) with both live `reqwest` execution
//! and deterministic JSONL record/replay (`TapeHttpClient`) for offline `prove.py` & CI.

use std::collections::BTreeMap;
use std::future::Future;
use std::path::{Path, PathBuf};
use std::pin::Pin;
use std::sync::Mutex;
use std::time::Duration;

use reqwest::header::{HeaderMap, HeaderName, HeaderValue, USER_AGENT};
use reqwest::redirect::Policy;
use serde::{Deserialize, Serialize};

pub const DEFAULT_EXPLORE_UA: &str =
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36";

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HttpRequest {
    pub method: String,
    pub url: String,
    #[serde(default)]
    pub headers: BTreeMap<String, String>,
    #[serde(default)]
    pub form_body: Option<BTreeMap<String, String>>,
    #[serde(default)]
    pub raw_body: Option<String>,
    #[serde(default)]
    pub proxy_url: Option<String>,
    #[serde(default = "default_timeout_ms")]
    pub timeout_ms: u64,
    #[serde(default = "default_max_bytes")]
    pub max_bytes: usize,
    #[serde(default = "default_true")]
    pub follow_redirects: bool,
}

fn default_timeout_ms() -> u64 {
    12_000
}

fn default_max_bytes() -> usize {
    2 * 1024 * 1024
}

fn default_true() -> bool {
    true
}

impl HttpRequest {
    pub fn get(url: impl Into<String>) -> Self {
        Self {
            method: "GET".to_string(),
            url: url.into(),
            headers: BTreeMap::new(),
            form_body: None,
            raw_body: None,
            proxy_url: None,
            timeout_ms: default_timeout_ms(),
            max_bytes: default_max_bytes(),
            follow_redirects: true,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HttpResponse {
    pub status: u16,
    pub final_url: String,
    pub headers: BTreeMap<String, String>,
    pub set_cookies: Vec<String>,
    pub body: Vec<u8>,
}

impl HttpResponse {
    pub fn header(&self, name: &str) -> &str {
        self.headers
            .get(&name.to_ascii_lowercase())
            .map(String::as_str)
            .unwrap_or("")
    }

    pub fn text_lossy(&self) -> String {
        String::from_utf8_lossy(&self.body).into_owned()
    }
}

pub type BoxHttpFuture<'a> = Pin<Box<dyn Future<Output = Result<HttpResponse, String>> + Send + 'a>>;

pub trait ExploreHttpClient: Send + Sync {
    fn send<'a>(&'a self, req: HttpRequest) -> BoxHttpFuture<'a>;
}

/// Production route-aware HTTP client. Never silently downgrades a broken proxy to direct.
#[derive(Default)]
pub struct LiveHttpClient {
    clients: Mutex<BTreeMap<(Option<String>, bool), reqwest::Client>>,
}

impl LiveHttpClient {
    pub fn new() -> Self {
        Self::default()
    }

    fn client_for(&self, proxy_url: Option<&str>, follow: bool) -> Result<reqwest::Client, String> {
        let key = (proxy_url.map(str::to_string), follow);
        let mut guard = self.clients.lock().unwrap_or_else(|e| e.into_inner());
        if let Some(c) = guard.get(&key) {
            return Ok(c.clone());
        }
        let mut builder = reqwest::Client::builder()
            .redirect(if follow { Policy::limited(10) } else { Policy::none() })
            .pool_idle_timeout(Duration::from_secs(30));
        if let Some(p) = proxy_url {
            let proxy = reqwest::Proxy::all(p).map_err(|e| format!("invalid proxy URL: {e}"))?;
            builder = builder.proxy(proxy);
        }
        let client = builder.build().map_err(|e| format!("http client init: {e}"))?;
        guard.insert(key, client.clone());
        Ok(client)
    }
}

impl ExploreHttpClient for LiveHttpClient {
    fn send<'a>(&'a self, req: HttpRequest) -> BoxHttpFuture<'a> {
        Box::pin(async move {
            let client = self.client_for(req.proxy_url.as_deref(), req.follow_redirects)?;
            let method = reqwest::Method::from_bytes(req.method.as_bytes())
                .map_err(|e| format!("invalid HTTP method: {e}"))?;
            let mut hdrs = HeaderMap::new();
            hdrs.insert(USER_AGENT, HeaderValue::from_static(DEFAULT_EXPLORE_UA));
            for (k, v) in &req.headers {
                if let (Ok(name), Ok(val)) = (
                    HeaderName::from_bytes(k.as_bytes()),
                    HeaderValue::from_str(v),
                ) {
                    hdrs.insert(name, val);
                }
            }
            let mut rb = client.request(method, &req.url).headers(hdrs);
            if let Some(form) = &req.form_body {
                let mut ser = url::form_urlencoded::Serializer::new(String::new());
                for (k, v) in form {
                    ser.append_pair(k, v);
                }
                let encoded = ser.finish();
                rb = rb
                    .header("content-type", "application/x-www-form-urlencoded; charset=UTF-8")
                    .body(encoded);
            } else if let Some(body) = &req.raw_body {
                rb = rb.body(body.clone());
            }
            let timeout = Duration::from_millis(req.timeout_ms.clamp(500, 60_000));
            let resp = tokio::time::timeout(timeout, rb.send())
                .await
                .map_err(|_| "request timed out".to_string())?
                .map_err(|e| format!("http error: {e}"))?;

            let status = resp.status().as_u16();
            let final_url = resp.url().to_string();
            let mut headers = BTreeMap::new();
            let mut set_cookies = Vec::new();
            for (k, v) in resp.headers() {
                if let Ok(vs) = v.to_str() {
                    let kl = k.as_str().to_ascii_lowercase();
                    if kl == "set-cookie" {
                        set_cookies.push(vs.to_string());
                    }
                    headers.insert(kl, vs.to_string());
                }
            }
            let mut body = Vec::new();
            if req.max_bytes > 0 && !req.method.eq_ignore_ascii_case("HEAD") {
                use futures_util::StreamExt;
                let mut stream = resp.bytes_stream();
                while let Some(chunk) = stream.next().await {
                    let bytes = chunk.map_err(|e| format!("body read error: {e}"))?;
                    let rem = req.max_bytes.saturating_sub(body.len());
                    if rem == 0 {
                        break;
                    }
                    body.extend_from_slice(&bytes[..bytes.len().min(rem)]);
                    if body.len() >= req.max_bytes {
                        break;
                    }
                }
            }
            Ok(HttpResponse {
                status,
                final_url,
                headers,
                set_cookies,
                body,
            })
        })
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct TapeEntry {
    key: String,
    response: HttpResponse,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TapeMode {
    Record,
    Replay,
}

/// Deterministic JSONL record/replay HTTP client for offline Wave 7 `prove.py` & CI.
pub struct TapeHttpClient {
    mode: TapeMode,
    tape_path: PathBuf,
    inner: Option<LiveHttpClient>,
    entries: Mutex<BTreeMap<String, Vec<HttpResponse>>>,
}

impl TapeHttpClient {
    pub fn replay(tape_path: impl AsRef<Path>) -> Result<Self, String> {
        let raw = std::fs::read_to_string(tape_path.as_ref())
            .map_err(|e| format!("read tape failed: {e}"))?;
        let mut map: BTreeMap<String, Vec<HttpResponse>> = BTreeMap::new();
        for line in raw.lines().filter(|l| !l.trim().is_empty()) {
            let entry: TapeEntry =
                serde_json::from_str(line).map_err(|e| format!("invalid tape line: {e}"))?;
            map.entry(entry.key).or_default().push(entry.response);
        }
        Ok(Self {
            mode: TapeMode::Replay,
            tape_path: tape_path.as_ref().to_path_buf(),
            inner: None,
            entries: Mutex::new(map),
        })
    }

    pub fn record(tape_path: impl AsRef<Path>) -> Self {
        Self {
            mode: TapeMode::Record,
            tape_path: tape_path.as_ref().to_path_buf(),
            inner: Some(LiveHttpClient::new()),
            entries: Mutex::new(BTreeMap::new()),
        }
    }

    fn key_for(req: &HttpRequest) -> String {
        format!("{}|{}|{}", req.method.to_ascii_uppercase(), req.url, req.follow_redirects)
    }
}

impl ExploreHttpClient for TapeHttpClient {
    fn send<'a>(&'a self, req: HttpRequest) -> BoxHttpFuture<'a> {
        Box::pin(async move {
            let key = Self::key_for(&req);
            match self.mode {
                TapeMode::Replay => {
                    let mut map = self.entries.lock().unwrap_or_else(|e| e.into_inner());
                    let queue = map
                        .get_mut(&key)
                        .ok_or_else(|| format!("[TAPE_MISS] {key}"))?;
                    if queue.is_empty() {
                        return Err(format!("[TAPE_EXHAUSTED] {key}"));
                    }
                    Ok(queue.remove(0))
                }
                TapeMode::Record => {
                    let inner = self.inner.as_ref().ok_or("no inner client")?;
                    let resp = inner.send(req).await?;
                    if let Some(parent) = self.tape_path.parent() {
                        let _ = std::fs::create_dir_all(parent);
                    }
                    let line = serde_json::to_string(&TapeEntry {
                        key,
                        response: resp.clone(),
                    })
                    .map_err(|e| e.to_string())?;
                    use std::io::Write;
                    let mut file = std::fs::OpenOptions::new()
                        .create(true)
                        .append(true)
                        .open(&self.tape_path)
                        .map_err(|e| format!("tape write: {e}"))?;
                    let _ = writeln!(file, "{line}");
                    Ok(resp)
                }
            }
        })
    }
}

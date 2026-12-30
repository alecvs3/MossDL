use futures_util::StreamExt;
use reqwest::{header::HeaderMap, Client, StatusCode};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::io::{self, BufRead};
use std::path::{Component, Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::fs::{self, File, OpenOptions};
use tokio::io::{AsyncReadExt, AsyncWriteExt};

#[global_allocator]
static GLOBAL: mimalloc::MiMalloc = mimalloc::MiMalloc;
#[path = "transfer_core/adblock.rs"]
mod adblock;
#[path = "transfer_core/checkpoint.rs"]
mod checkpoint;
#[path = "transfer_core/checksum.rs"]
mod checksum;
#[path = "transfer_core/dns.rs"]
mod dns;
#[path = "transfer_core/explore_fast.rs"]
mod explore_fast;
use mossdl_explore_rank::{contextual, dom_menus, dom_tools, explore_gbdt, explore_pick, explore_ranker};
#[path = "transfer_core/telemetry_sink.rs"]
mod telemetry_sink;
#[path = "transfer_core/hls.rs"]
mod hls;
#[path = "transfer_core/hosts.rs"]
mod hosts;
#[path = "transfer_core/http_guards.rs"]
mod http_guards;
#[path = "transfer_core/limiter.rs"]
mod limiter;
#[path = "transfer_core/mega.rs"]
mod mega;
#[path = "transfer_core/mem.rs"]
mod mem;
#[path = "transfer_core/mirrors.rs"]
mod mirrors;
#[path = "transfer_core/orchestrator/mod.rs"]
mod orchestrator;
#[path = "transfer_core/pace.rs"]
mod pace;
#[path = "transfer_core/planner.rs"]
mod planner;
#[path = "transfer_core/range_budget.rs"]
mod range_budget;
#[path = "transfer_core/range_policy.rs"]
mod range_policy;
#[path = "transfer_core/ranges.rs"]
mod ranges;
#[path = "transfer_core/refusals.rs"]
mod refusals;
#[path = "transfer_core/remote_zip.rs"]
mod remote_zip;
#[path = "transfer_core/repair.rs"]
mod repair;
#[path = "transfer_core/retry.rs"]
mod retry;
#[path = "transfer_core/scheduler.rs"]
mod scheduler;
#[path = "transfer_core/session.rs"]
mod session;
#[path = "transfer_core/storage.rs"]
mod storage;
#[path = "transfer_core/tunnel/mod.rs"]
mod tunnel;
#[path = "transfer_core/stream_record.rs"]
mod stream_record;
#[path = "transfer_core/validator_check.rs"]
mod validator_check;
#[path = "transfer_core/wanted.rs"]
mod wanted;
#[path = "transfer_core/writer.rs"]
mod writer;

use limiter::{HierarchicalLimiter, RateLimiter, TransferLimiters};
use retry::{parse_retry_after, sleep_retry, sleep_retry_productive, Backoff};

/// Smallest first range worth its own connection.
const MIN_INITIAL_RANGE: u64 = 1024 * 1024;
/// Payload progress that clears a worker's earlier connection failures.
const RETRY_PROGRESS: u64 = 64 * 1024;

/// What every transfer in the process shares.
#[derive(Default)]
struct Shared {
    budget: Arc<range_budget::Budget>,
    hosts: Arc<hosts::Hosts>,
    limiter: Arc<RateLimiter>,
    transfer_limiters: Arc<TransferLimiters>,
}

#[derive(Serialize)]
struct ProgressParams<'a> {
    transfer_id: Option<&'a str>,
    bytes: u64,
    total: Option<u64>,
}

#[derive(Serialize)]
struct ProgressNotification<'a> {
    jsonrpc: &'static str,
    method: &'static str,
    params: ProgressParams<'a>,
}

fn emit_progress(transfer_id: Option<&str>, bytes: u64, total: Option<u64>) {
    session::emit_serializable(&ProgressNotification {
        jsonrpc: "2.0",
        method: "progress",
        params: ProgressParams {
            transfer_id,
            bytes,
            total,
        },
    });
}

#[derive(Debug, Deserialize)]
struct RpcRequest {
    id: serde_json::Value,
    method: String,
    params: serde_json::Value,
}

#[derive(Debug, Serialize)]
struct RpcResponse<T: Serialize> {
    jsonrpc: &'static str,
    id: serde_json::Value,
    result: Option<T>,
    error: Option<RpcError>,
}

#[derive(Debug, Serialize)]
struct RpcError {
    code: String,
    message: String,
}

/// A provider transform applied to bytes as they arrive.
///
/// This mirrors the `postprocess` dict the Python providers already produce,
/// so MEGA and Transfer.it links need no new plumbing above the transport.
#[derive(Debug, Deserialize, Clone)]
struct TransformSpec {
    #[serde(rename = "type")]
    kind: String,
    #[serde(default)]
    key_a32: Vec<u32>,
}

impl TransformSpec {
    /// A cipher for one worker. Each range decrypts independently, so every
    /// worker needs its own keystream rather than sharing one.
    fn cipher(&self) -> Result<mega::MegaCtr, String> {
        match self.kind.as_str() {
            "mega-ctr" => mega::MegaCtr::new(&self.key_a32),
            other => Err(format!("unsupported transform: {other}")),
        }
    }
}

#[derive(Deserialize, Clone)]
struct DownloadParams {
    #[serde(default)]
    no_clobber: bool,
    url: String,
    root: String,
    relative_path: String,
    #[serde(default)]
    headers: HashMap<String, String>,
    size: Option<u64>,
    #[serde(default = "default_segments")]
    max_segments: usize,
    #[serde(default = "default_min_segment")]
    min_segment_size: u64,
    #[serde(default = "default_retries")]
    max_retries: usize,
    checksum: Option<String>,
    #[serde(default)]
    bandwidth_bytes_per_second: Option<u64>,
    #[serde(default)]
    transfer_bandwidth_bytes_per_second: Option<u64>,
    #[serde(default)]
    planner_mode: planner::Mode,
    planner_global_limit: Option<usize>,
    planner_origin_limit: Option<usize>,
    #[serde(default)]
    planner_priority: u8,
    planner_route: Option<String>,
    /// Proxy URL for the task's route profile: `http://`, `socks5://` or
    /// `socks5h://`. Absent for direct routes and for OS-level routes
    /// (system VPN, WireGuard) where the kernel already moves the packets.
    proxy: Option<String>,
    /// Decryption applied while the bytes are in flight, when the provider
    /// serves ciphertext.
    transform: Option<TransformSpec>,
    /// Number of queued + active files sharing this origin (supplied by engine
    /// so batch downloads choose single-stream immediately on file 1).
    #[serde(default)]
    origin_queue_files: Option<usize>,
    /// Total queued + active bytes sharing this origin.
    #[serde(default)]
    origin_queue_bytes: Option<u64>,
    /// Verified remote file size supplied by caller/resolve metadata to allow
    /// skipping the initial probe HTTP round-trip.
    #[serde(default)]
    known_size: Option<u64>,
    /// Whether the origin is verified to support HTTP byte ranges (`Accept-Ranges: bytes`).
    #[serde(default)]
    known_accept_ranges: Option<bool>,
    /// Optional per-request byte cap for hosts/CDNs (e.g. YouTube `googlevideo.com`)
    /// that reject open-ended `Range: bytes=0-` or oversized Range requests with 403.
    #[serde(default)]
    max_range_bytes: Option<u64>,
    /// Names this transfer so progress can be attributed and pause or cancel
    /// can find it while many run in one process.
    #[serde(default)]
    transfer_id: Option<String>,
    /// Write Windows Mark-of-the-Web (`Zone.Identifier` ADS) on completion (defaults to `true`).
    #[serde(default)]
    mark_of_the_web: Option<bool>,
    /// Optional referring page URL recorded in `Zone.Identifier` (`ReferrerUrl=`).
    #[serde(default)]
    referrer_url: Option<String>,
    /// When `true`, skip clamping `max_segments` on HDD/USB/Network storage.
    #[serde(default)]
    storage_concurrency_override: bool,
    #[serde(skip)]
    skip_probe_active: bool,
    #[serde(skip)]
    limiter: Option<HierarchicalLimiter>,
    #[serde(skip)]
    control: Option<Arc<session::TransferControl>>,
}

impl DownloadParams {
    /// `Err` once the engine has asked this transfer to stop.
    fn check_control(&self) -> Result<(), String> {
        match self.control.as_ref() {
            Some(control) => control.check(),
            None => Ok(()),
        }
    }

    fn transfer_id(&self) -> Option<&str> {
        self.transfer_id.as_deref()
    }

    /// A speed cap is in force right now.
    fn limited(&self) -> bool {
        self.limiter.as_ref().is_some_and(|limiter| limiter.active())
    }

    async fn stopped(&self) -> String {
        match &self.control {
            Some(control) => control.stopped().await,
            None => std::future::pending().await,
        }
    }

    async fn interruptible<T>(&self, operation: impl std::future::Future<Output = T>) -> Result<T, String> {
        tokio::select! {
            biased;
            stop = self.stopped() => Err(stop),
            result = operation => Ok(result),
        }
    }
}

#[derive(Debug, Serialize)]
struct DownloadResult {
    path: String,
    bytes: u64,
    sha256: String,
    segments: usize,
    #[serde(skip_serializing_if = "Option::is_none")]
    verified_algorithm: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    verified_digest: Option<String>,
    html_checked: bool,
}

fn default_segments() -> usize {
    8
}
fn default_min_segment() -> u64 {
    16 * 1024 * 1024
}
fn default_retries() -> usize {
    4
}

#[derive(Debug)]
struct Probe {
    size: Option<u64>,
    ranges: bool,
    validator: Option<String>,
    /// The probe's own response, body unread, starting at byte 0. It becomes
    /// the first worker's stream so the probe costs no extra request.
    stream: Option<reqwest::Response>,
    /// Populated when the server rejected an open-ended or oversized probe with
    /// HTTP 403 but accepted a bounded `Range: bytes=0-<cap-1>` request.
    discovered_max_range_bytes: Option<u64>,
    /// Server-announced digest headers (`Repr-Digest`, `Digest`, `Content-MD5`, `x-goog-hash`).
    /// Non-authoritative hints: mismatch warns without failing the download.
    server_digests: Vec<http_guards::ServerDigest>,
    /// Unexpected compressed `Content-Encoding` reported by the origin (if any).
    content_encoding: Option<String>,
}

const SKIP_PROBE_FALLBACK_PREFIX: &str = "SKIP_PROBE_FALLBACK:";

#[derive(Debug, Clone, PartialEq, Eq)]
enum SkipProbeDecision {
    Use { size: u64 },
    Disqualified { reason: &'static str },
}

fn file_version(headers: &HeaderMap) -> Option<String> {
    headers
        .get(reqwest::header::ETAG)
        .or_else(|| headers.get(reqwest::header::LAST_MODIFIED))
        .and_then(|value| value.to_str().ok())
        .map(str::to_owned)
}

fn evaluate_skip_probe(
    known_size: Option<u64>,
    known_accept_ranges: Option<bool>,
    has_partial_state: bool,
) -> SkipProbeDecision {
    let Some(size) = known_size.filter(|&s| s > 0) else {
        return SkipProbeDecision::Disqualified {
            reason: if known_size == Some(0) {
                "known_size_zero"
            } else {
                "missing_known_size"
            },
        };
    };
    if known_accept_ranges != Some(true) {
        return SkipProbeDecision::Disqualified {
            reason: match known_accept_ranges {
                Some(false) => "accept_ranges_false",
                None => "missing_accept_ranges",
                Some(true) => unreachable!(),
            },
        };
    }
    if has_partial_state {
        return SkipProbeDecision::Disqualified {
            reason: "existing_partial_state",
        };
    }
    SkipProbeDecision::Use { size }
}

fn safe_destination(root: &str, relative: &str) -> Result<PathBuf, String> {
    let relative_path = Path::new(relative);
    if relative_path.as_os_str().is_empty() {
        return Err("empty destination path".into());
    }
    for component in relative_path.components() {
        if matches!(
            component,
            Component::ParentDir | Component::RootDir | Component::Prefix(_)
        ) {
            return Err("destination path escapes root".into());
        }
    }
    Ok(Path::new(root).join(relative_path))
}

fn is_html_target(relative_path: &str) -> bool {
    let lower = relative_path.to_ascii_lowercase();
    lower.ends_with(".html") || lower.ends_with(".htm") || lower.ends_with(".xhtml")
}

fn rejects_html_response(params: &DownloadParams, content_type: Option<&str>) -> bool {
    !is_html_target(&params.relative_path)
        && content_type
            .unwrap_or_default()
            .to_ascii_lowercase()
            .starts_with("text/html")
}

/// In-memory byte-0 HTML prefix sniffer (mirrors `engine/reliability.py`
/// `verify_file`), so completed files never need to be reopened from disk
/// (saving an extra Windows Defender scan open/close).
struct HtmlPrefixSniffer {
    active: bool,
    checked: bool,
    buf: Vec<u8>,
}

impl HtmlPrefixSniffer {
    fn new(params: &DownloadParams, starts_at_zero: bool) -> Self {
        let html_target = is_html_target(&params.relative_path);
        Self {
            active: starts_at_zero && !html_target,
            checked: html_target,
            buf: Vec::new(),
        }
    }

    fn feed(&mut self, offset: u64, data: &[u8]) -> Result<(), String> {
        if !self.active || self.checked || data.is_empty() {
            return Ok(());
        }
        if offset > 512 {
            self.active = false;
            return Ok(());
        }
        let expected = self.buf.len() as u64;
        if offset == expected {
            let take = (512 - self.buf.len()).min(data.len());
            self.buf.extend_from_slice(&data[..take]);
            if self.buf.len() >= 512 {
                self.evaluate()?;
            }
        }
        Ok(())
    }

    fn finish(&mut self) -> Result<bool, String> {
        if self.active && !self.checked && !self.buf.is_empty() {
            self.evaluate()?;
        }
        Ok(self.checked)
    }

    fn evaluate(&mut self) -> Result<(), String> {
        self.checked = true;
        self.active = false;
        let trimmed = self.buf.trim_ascii_start();
        let lower: Vec<u8> = trimmed.iter().take(16).map(u8::to_ascii_lowercase).collect();
        if lower.starts_with(b"<!doctype html")
            || lower.starts_with(b"<html")
            || lower.starts_with(b"<head")
            || lower.starts_with(b"<body")
        {
            let text = String::from_utf8_lossy(&self.buf);
            let msg = extract_html_error_message(&text)
                .unwrap_or_else(|| "provider returned an HTML error page instead of a file".into());
            return Err(msg);
        }
        Ok(())
    }
}

fn extract_html_error_message(html: &str) -> Option<String> {
    let lower = html.to_ascii_lowercase();
    if lower.contains("quota exceeded") || lower.contains("too many users have viewed or downloaded") {
        return Some("Google Drive quota exceeded: Too many users have downloaded this file recently. Google limits public downloads per file/IP for up to 24 hours.".into());
    }
    if let Some(start) = lower.find("<title>") {
        if let Some(end) = lower[start + 7..].find("</title>") {
            let title = html[start + 7..start + 7 + end].trim();
            if !title.is_empty() {
                return Some(format!("provider returned error page: {title}"));
            }
        }
    }
    None
}

fn headers(values: &HashMap<String, String>) -> Result<HeaderMap, String> {
    let mut output = HeaderMap::new();
    for (name, value) in values {
        let name =
            reqwest::header::HeaderName::from_bytes(name.as_bytes()).map_err(|e| e.to_string())?;
        let value = reqwest::header::HeaderValue::from_str(value).map_err(|e| e.to_string())?;
        output.insert(name, value);
    }
    Ok(output)
}

/// Fallback bounded probe size when an origin rejects open-ended `Range: bytes=0-`
/// (or an oversized Range) with HTTP 403, such as YouTube `googlevideo.com`.
const BOUNDED_PROBE_FALLBACK_BYTES: u64 = 1024 * 1024;

/// One `Range: bytes=0-` (or bounded `bytes=0-<cap-1>`) GET that is both the
/// probe and the start of the payload. A 206 proves range support and carries
/// the authoritative size in Content-Range (MEGA-style storage nodes publish
/// rounded sizes elsewhere); a 200 means the host ignores ranges. Either way the
/// response is handed on unread, so no HEAD or `bytes=0-0` round trip precedes
/// the data.
async fn probe(client: &Client, params: &DownloadParams, request_headers: &HeaderMap) -> Result<Probe, String> {
    // The probe gets the same transport retries as the transfer itself: one
    // refused connection on a busy host must not fail a file before it starts.
    let mut backoff = Backoff::default();
    let mut attempt = 0;
    let mut probe_cap = params.max_range_bytes.filter(|&n| n > 0);
    let mut discovered_cap: Option<u64> = None;
    let mut probe_headers = request_headers.clone();
    let mut sec_fetch_tried = false;
    let response = loop {
        params.check_control()?;
        let range_header = match probe_cap {
            Some(cap) => format!("bytes=0-{}", cap.saturating_sub(1)),
            None => "bytes=0-".to_string(),
        };
        let request = client
            .get(&params.url)
            .headers(probe_headers.clone())
            .header(reqwest::header::ACCEPT_ENCODING, "identity")
            .header(reqwest::header::RANGE, range_header.clone())
            .send();
        let sent = params.interruptible(request).await?;
        match sent {
            Ok(response)
                if response.status() == StatusCode::UNAUTHORIZED
                    && params.proxy.is_none()
                    && params.planner_route.as_deref().is_none_or(|r| r == "direct")
                    && !http_guards::has_explicit_auth(&params.url, &probe_headers) =>
            {
                let try_v6 = response
                    .remote_addr()
                    .map(|addr| addr.is_ipv4())
                    .unwrap_or(false);
                eprintln!(
                    "[IP_FAMILY_RETRY] no-auth HTTP 401 on probe; retrying once via {}",
                    if try_v6 { "IPv6" } else { "IPv4" }
                );
                if let Ok(alt_client) = session::build_direct_ip_family_client(try_v6) {
                    let alt_req = alt_client
                        .get(&params.url)
                        .headers(probe_headers.clone())
                        .header(reqwest::header::ACCEPT_ENCODING, "identity")
                        .header(reqwest::header::RANGE, range_header)
                        .send();
                    if let Ok(Ok(alt_resp)) = params.interruptible(alt_req).await {
                        if alt_resp.status().is_success() || alt_resp.status() == StatusCode::RANGE_NOT_SATISFIABLE {
                            break alt_resp;
                        }
                    }
                }
                break response;
            }
            Ok(response) if response.status() == StatusCode::FORBIDDEN && !sec_fetch_tried => {
                sec_fetch_tried = true;
                let mut updated = probe_headers.clone();
                if http_guards::apply_sec_fetch_headers(&mut updated) {
                    eprintln!("[SEC_FETCH_RETRY] HTTP 403 on probe; retrying once with coherent browser Sec-Fetch-* headers");
                    probe_headers = updated;
                    continue;
                }
                if probe_cap.is_none_or(|cap| cap > BOUNDED_PROBE_FALLBACK_BYTES) {
                    eprintln!(
                        "[PROBE_BOUNDED_FALLBACK] HTTP 403 on probe (cap={probe_cap:?}); retrying bounded {BOUNDED_PROBE_FALLBACK_BYTES}B"
                    );
                    probe_cap = Some(BOUNDED_PROBE_FALLBACK_BYTES);
                    discovered_cap = Some(BOUNDED_PROBE_FALLBACK_BYTES);
                    continue;
                }
                if attempt < params.max_retries {
                    eprintln!("[PROBE_REFUSED] attempt {attempt}: HTTP {}", response.status());
                    attempt += 1;
                    params.interruptible(sleep_retry(Some(&response), &mut backoff)).await?;
                } else {
                    break response;
                }
            }
            Ok(response)
                if response.status() == StatusCode::FORBIDDEN
                    && probe_cap.is_none_or(|cap| cap > BOUNDED_PROBE_FALLBACK_BYTES) =>
            {
                eprintln!(
                    "[PROBE_BOUNDED_FALLBACK] HTTP 403 on probe (cap={probe_cap:?}); retrying bounded {BOUNDED_PROBE_FALLBACK_BYTES}B"
                );
                probe_cap = Some(BOUNDED_PROBE_FALLBACK_BYTES);
                discovered_cap = Some(BOUNDED_PROBE_FALLBACK_BYTES);
                continue;
            }
            Ok(response)
                if response.status().as_u16() != 509
                    && (response.status() == StatusCode::TOO_MANY_REQUESTS
                        || response.status() == StatusCode::FORBIDDEN
                        || response.status().is_server_error())
                    && attempt < params.max_retries =>
            {
                eprintln!("[PROBE_REFUSED] attempt {attempt}: HTTP {}", response.status());
                attempt += 1;
                params.interruptible(sleep_retry(Some(&response), &mut backoff)).await?;
            }
            Ok(response) => break response,
            Err(error) if attempt < params.max_retries => {
                eprintln!("probe attempt {attempt} failed: {}", describe_error(&error));
                attempt += 1;
                params.interruptible(sleep_retry(None, &mut backoff)).await?;
            }
            Err(error) => return Err(describe_error(&error)),
        }
    };
    let status = response.status();
    if status == StatusCode::RANGE_NOT_SATISFIABLE {
        // `bytes=0-` is unsatisfiable only for an empty object; Content-Range
        // then reads `bytes */0`. The caller reports the empty file.
        let size = content_range_total(response.headers()).or(params.size);
        return Ok(Probe {
            size,
            ranges: false,
            validator: None,
            stream: None,
            discovered_max_range_bytes: None,
            server_digests: Vec::new(),
            content_encoding: None,
        });
    }
    if !status.is_success() {
        return Err(structured_error(response, params).await);
    }
    if rejects_html_response(params, response.headers().get(reqwest::header::CONTENT_TYPE).and_then(|v| v.to_str().ok())) {
        let chunk = response.bytes().await.unwrap_or_default();
        let text = String::from_utf8_lossy(&chunk);
        let msg = extract_html_error_message(&text).unwrap_or_else(|| "provider returned an HTML error page instead of a file".into());
        return Err(msg);
    }
    let ranges = status == StatusCode::PARTIAL_CONTENT;
    let size = content_range_total(response.headers())
        .or(response.content_length().filter(|size| *size > 0))
        .or(params.size);
    let validator = file_version(response.headers());
    let server_digests = http_guards::parse_server_digests(response.headers());
    if !server_digests.is_empty() {
        eprintln!("[SERVER_DIGEST_HINT] parsed {} server-announced digest header(s)", server_digests.len());
    }
    let content_encoding = http_guards::unexpected_content_encoding(response.headers());
    if let Some(ref enc) = content_encoding {
        eprintln!("[UNEXPECTED_CONTENT_ENCODING] origin returned Content-Encoding: {enc} on file transfer; raw byte-range resume disabled");
    }
    Ok(Probe {
        size,
        ranges: ranges && content_encoding.is_none(),
        validator,
        stream: Some(response),
        discovered_max_range_bytes: if ranges { discovered_cap } else { None },
        server_digests,
        content_encoding,
    })
}

/// The object size from `Content-Range: bytes a-b/total`, if the host gave one.
fn content_range_total(headers: &HeaderMap) -> Option<u64> {
    headers
        .get(reqwest::header::CONTENT_RANGE)
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.rsplit('/').next())
        .and_then(|v| v.parse().ok())
}

/// Structured, retryable transport classification shared with the Python engine.
fn transport_signal_code(status: StatusCode, headers: &HeaderMap) -> String {
    let retry_after = parse_retry_after(headers)
        .or_else(|| {
            headers
                .get("x-mega-time-left")
                .and_then(|v| v.to_str().ok())
                .and_then(|s| s.trim().parse::<f64>().ok())
                .filter(|v| v.is_finite() && *v > 0.0)
        })
        .unwrap_or(0.0);
    let code = status.as_u16();
    let category = if code == 509 {
        "QUOTA"
    } else if code == 429 || code == 403 {
        "THROTTLED"
    } else if status.is_server_error() || code == 408 || code == 425 {
        "RETRYABLE"
    } else if code == 401 || code == 407 {
        "AUTH"
    } else {
        "HTTP"
    };
    format!("{category}:{code}:{retry_after:.3}")
}

fn is_retryable_transport_error(message: &str) -> bool {
    message.starts_with("THROTTLED:") || message.starts_with("RETRYABLE:") || message.starts_with("AUTH:")
}

async fn structured_error(response: reqwest::Response, params: &DownloadParams) -> String {
    let status = response.status();
    let mut message = transport_signal_code(status, response.headers());
    if status == StatusCode::FORBIDDEN || status == StatusCode::TOO_MANY_REQUESTS {
        let content_type = response
            .headers()
            .get(reqwest::header::CONTENT_TYPE)
            .and_then(|value| value.to_str().ok());
        if rejects_html_response(params, content_type) {
            let body = response.bytes().await.unwrap_or_default();
            let text = String::from_utf8_lossy(&body);
            if let Some(detail) = extract_html_error_message(&text) {
                message.push(' ');
                message.push_str(&detail);
            }
        }
    }
    message
}

/// A transport error with its causes: reqwest's own message ("error sending
/// request") says nothing about whether the connect was refused, reset or timed out.
fn describe_error(error: &(dyn std::error::Error + 'static)) -> String {
    let mut message = error.to_string();
    let mut source = error.source();
    while let Some(cause) = source {
        message.push_str(": ");
        message.push_str(&cause.to_string());
        source = cause.source();
    }
    message
}

/// Minimum file size before marking an NTFS part file sparse (smaller files
/// finish zero-fill faster than the extra DeviceIoControl overhead).
const SPARSE_MIN_SIZE: u64 = 5 * 1024 * 1024;

#[cfg(windows)]
fn set_sparse(file: &std::fs::File, sparse: bool) -> Result<(), String> {
    use std::os::windows::io::AsRawHandle;

    #[repr(C)]
    struct FileSetSparseBuffer {
        set_sparse: u8,
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn DeviceIoControl(
            hdevice: *mut std::ffi::c_void,
            dwiocontrolcode: u32,
            lpinbuffer: *const std::ffi::c_void,
            ninbuffersize: u32,
            lpoutbuffer: *mut std::ffi::c_void,
            noutbuffersize: u32,
            lpbytesreturned: *mut u32,
            lpoverlapped: *mut std::ffi::c_void,
        ) -> i32;
    }

    const FSCTL_SET_SPARSE: u32 = 0x000900C4;
    let handle = file.as_raw_handle();
    let input = FileSetSparseBuffer { set_sparse: u8::from(sparse) };
    let mut bytes_returned: u32 = 0;
    let ok = unsafe {
        DeviceIoControl(
            handle as *mut std::ffi::c_void,
            FSCTL_SET_SPARSE,
            (&raw const input).cast(),
            std::mem::size_of::<FileSetSparseBuffer>() as u32,
            std::ptr::null_mut(),
            0,
            &mut bytes_returned,
            std::ptr::null_mut(),
        )
    };
    if ok == 0 {
        return Err(format!(
            "DeviceIoControl(FSCTL_SET_SPARSE={sparse}) failed: {}",
            std::io::Error::last_os_error()
        ));
    }
    Ok(())
}

#[cfg(not(windows))]
fn set_sparse(_file: &std::fs::File, _sparse: bool) -> Result<(), String> {
    Ok(())
}

#[allow(unused_mut)]
fn write_at_offset(file: &std::fs::File, mut offset: u64, mut buf: &[u8]) -> Result<(), String> {
    #[cfg(windows)]
    {
        use std::os::windows::fs::FileExt;
        while !buf.is_empty() {
            let written = file
                .seek_write(buf, offset)
                .map_err(|e| format!("seek_write failed at offset {offset}: {e}"))?;
            if written == 0 {
                return Err(format!("seek_write returned 0 bytes at offset {offset}"));
            }
            buf = &buf[written..];
            offset += written as u64;
        }
        Ok(())
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::FileExt;
        file.write_all_at(buf, offset)
            .map_err(|e| format!("write_all_at failed at offset {offset}: {e}"))
    }
    #[cfg(not(any(windows, unix)))]
    {
        compile_error!("unsupported platform for positional I/O");
    }
}

/// Counts a range worker as streaming for as long as it holds a 206 response.
struct StreamingGuard(Arc<AtomicUsize>);

impl StreamingGuard {
    fn enter(counter: &Arc<AtomicUsize>) -> Self {
        counter.fetch_add(1, Ordering::AcqRel);
        Self(counter.clone())
    }
}

impl Drop for StreamingGuard {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::AcqRel);
    }
}

async fn download_range(
    client: Client,
    params: DownloadParams,
    request_headers: Arc<HeaderMap>,
    start: u64,
    sink: writer::Sink,
    trackers: scheduler::Trackers,
    range_scheduler: Arc<scheduler::RangeScheduler>,
    version: checkpoint::FileVersion,
    metrics: Arc<ranges::Metrics>,
    retire: Arc<session::TransferControl>,
    initial: Option<reqwest::Response>,
    connection: hosts::Connection,
    link: hosts::Link,
    pace: Arc<pace::Pace>,
) -> Result<u64, String> {
    let bound = || trackers.end.load(Ordering::Acquire);
    let stopped = || async {
        tokio::select! {
            biased;
            reason = params.stopped() => reason,
            _ = retire.stopped() => ranges::RETIRED.to_string(),
        }
    };
    let publish = |owned| trackers.current.store(owned, Ordering::Release);
    // One keystream per worker. Seeking to each chunk's absolute offset means
    // a retry or a stolen range needs no special handling here.
    let mut transform = params.transform.as_ref().map(TransformSpec::cipher).transpose()?;
    let mut html_sniffer = HtmlPrefixSniffer::new(&params, start == 0);
    let mut current_offset = start;
    let mut backoff = Backoff::default();
    // The probe's open `bytes=0-` response, already 206 from byte 0: this
    // worker's first attempt streams it instead of sending a request.
    let mut initial = initial.filter(|_| start == 0);
    let mut retried_200 = false;
    // A failure is only final for a worker whose siblings cannot take over.
    let give_up = |error: String| {
        if metrics.streaming.load(Ordering::Acquire) > 0 {
            format!("{}{error}", ranges::DROPPED)
        } else {
            error
        }
    };
    let mut attempt = 0;
    let mut progress_mark = start;
    while attempt <= params.max_retries {
        params.check_control()?;
        if current_offset - progress_mark >= RETRY_PROGRESS {
            // It delivered since it last failed: a long range on a flaky link
            // is not limited to a fixed number of drops over its lifetime.
            progress_mark = current_offset;
            attempt = 0;
            backoff = Backoff::default();
        }
        if retire.check().is_err() {
            return Err(ranges::RETIRED.into());
        }
        // Check dynamic end boundary (may have been truncated by a thief or absorbed)
        if trackers.is_absorbed() {
            return Ok(current_offset - start);
        }
        let effective_end = bound();
        if current_offset > effective_end {
            if html_sniffer.finish()? {
                metrics.html_checked.store(true, Ordering::Release);
            }
            let written = current_offset - start;
            return Ok(written);
        }
        // Cap individual HTTP Range requests when either the caller/probe set
        // a per-request byte limit (e.g. YouTube googlevideo.com) or the host
        // exhibits periodic mid-stream drops.
        let effective_cap = match (params.max_range_bytes.filter(|&n| n > 0), link.fault_chunk_cap()) {
            (Some(a), Some(b)) => Some(a.min(b)),
            (Some(a), None) | (None, Some(a)) => Some(a),
            (None, None) => None,
        };
        let req_end = match effective_cap {
            Some(cap) if effective_end.saturating_sub(current_offset) >= cap => {
                current_offset.saturating_add(cap).saturating_sub(1).min(effective_end)
            }
            _ => effective_end,
        };
        let mut from_probe = false;
        let attempt_start = current_offset;
        let response = if let Some(response) = initial.take() {
            from_probe = true;
            response
        } else {
            let req_started = Instant::now();
            let mut req = client
                .get(&params.url)
                .headers((*request_headers).clone())
                .header(reqwest::header::ACCEPT_ENCODING, "identity")
                .header(
                    reqwest::header::RANGE,
                    format!("bytes={current_offset}-{req_end}"),
                );
            if let Some(tag) = version.get().and_then(Option::as_deref).filter(|tag| tag.starts_with('"')) {
                req = req.header(reqwest::header::IF_RANGE, tag);
            }
            let sent = tokio::select! {
                reason = stopped() => return Err(reason),
                response = req.send() => response,
            };
            match sent {
                Ok(response) => {
                    if response.status() == StatusCode::PARTIAL_CONTENT {
                        let ttfb = req_started.elapsed();
                        link.record_warm_rtt(ttfb.as_secs_f64());
                        metrics
                            .warm_ttfb_ns
                            .store(ttfb.as_nanos().min(u64::MAX as u128) as u64, Ordering::Relaxed);
                    }
                    response
                }
                Err(error) if attempt < params.max_retries => {
                    eprintln!("range attempt {attempt} failed: {}", describe_error(&error));
                    tokio::select! {
                        reason = stopped() => return Err(reason),
                        _ = sleep_retry(None, &mut backoff) => {}
                    }
                    attempt += 1;
                    continue;
                }
                Err(error) => return Err(give_up(describe_error(&error))),
            }
        };
        if response.status().as_u16() == 509 {
            return Err(structured_error(response, &params).await);
        }
        if response.status() == StatusCode::TOO_MANY_REQUESTS
            || response.status() == StatusCode::FORBIDDEN
            || response.status().is_server_error()
        {
            // Refused while sibling connections are streaming: the host is at its
            // connection limit. Give the range back now; a streaming worker adopts
            // it when it finishes, instead of this one sleeping on a slot.
            if attempt == params.max_retries || metrics.streaming.load(Ordering::Acquire) > 0 {
                return Err(structured_error(response, &params).await);
            }
            tokio::select! {
                reason = stopped() => return Err(reason),
                _ = sleep_retry(Some(&response), &mut backoff) => {}
            }
            attempt += 1;
            continue;
        }
        if response.status() == StatusCode::OK {
            if params.skip_probe_active {
                eprintln!(
                    "[SKIP_PROBE_FALLBACK] slot at {current_offset}: HTTP 200 to range request; falling back"
                );
                return Err(format!("{SKIP_PROBE_FALLBACK_PREFIX}unexpected_200"));
            }
            // This node ignored Range although the probe saw 206. Ask once more
            // straight away (a load-balanced pool may route elsewhere), then
            // fall back to one stream instead of sleeping through backoff.
            if !retried_200 && attempt < params.max_retries {
                retried_200 = true;
                eprintln!("[RANGE_IGNORED] slot at {current_offset}: HTTP 200 to a range request; retrying once");
                attempt += 1;
                continue;
            }
            eprintln!("[RANGE_IGNORED] slot at {current_offset}: HTTP 200 again; falling back to a single stream");
            return Err("UNEXPECTED_200".into());
        }
        if response.status() == StatusCode::RANGE_NOT_SATISFIABLE && params.skip_probe_active {
            eprintln!(
                "[SKIP_PROBE_FALLBACK] slot at {current_offset}: HTTP 416 Range Not Satisfiable; falling back"
            );
            return Err(format!("{SKIP_PROBE_FALLBACK_PREFIX}416_range_not_satisfiable"));
        }
        if response.status() != StatusCode::PARTIAL_CONTENT {
            return Err(structured_error(response, &params).await);
        }
        let streaming = StreamingGuard::enter(&metrics.streaming);
        let host_streaming = connection.streaming();
        let content_range = response
            .headers()
            .get(reqwest::header::CONTENT_RANGE)
            .and_then(|v| v.to_str().ok())
            .unwrap_or_default();
        let valid_content_range = if let Some(stripped) = content_range.strip_prefix("bytes ") {
            if let Some((bounds, total_str)) = stripped.split_once('/') {
                if let Some((first, last)) = bounds.split_once('-') {
                    if let (Ok(start_byte), Ok(end_byte)) = (first.parse::<u64>(), last.parse::<u64>()) {
                        let total_ok = if total_str == "*" {
                            true
                        } else if let Ok(total) = total_str.parse::<u64>() {
                            end_byte < total && params.size.is_none_or(|size| size == total)
                        } else {
                            false
                        };
                        start_byte == current_offset && end_byte >= start_byte && total_ok
                    } else {
                        false
                    }
                } else {
                    false
                }
            } else {
                false
            }
        } else {
            false
        };
        if !valid_content_range {
            if params.skip_probe_active {
                let actual_total = content_range_total(response.headers());
                eprintln!(
                    "[SKIP_PROBE_FALLBACK] slot at {current_offset}: Content-Range mismatch (header={content_range:?}, expected_size={:?}, actual_total={actual_total:?}); falling back",
                    params.known_size,
                );
                return Err(format!(
                    "{SKIP_PROBE_FALLBACK_PREFIX}content_range_mismatch:expected={:?}:actual={actual_total:?}",
                    params.known_size,
                ));
            }
            return Err("invalid Content-Range".into());
        }
        let actual = file_version(response.headers());
        let expected = version.get_or_init(|| actual.clone());
        if let (Some(expected), Some(actual)) = (expected, &actual) {
            if expected != actual {
                if params.skip_probe_active {
                    eprintln!("[SKIP_PROBE_FALLBACK] slot at {current_offset}: the file's version tag differs between responses; falling back");
                    return Err(format!("{SKIP_PROBE_FALLBACK_PREFIX}validator_changed"));
                }
                return Err("validator changed".into());
            }
        }
        let mut stream = response.bytes_stream();
        let mut stream_error = None;
        let mut whole_body = false;
        // Received bytes gather here and reach the writer a batch at a time.
        // The scheduler's tracker follows what the writer owns, so an adopter
        // never skips bytes still sitting in this buffer.
        let mut batch = writer::Batch::new(current_offset);
        let stall = Duration::from_secs(15);
        let mut stall_at = tokio::time::Instant::now() + stall;
        let timer = tokio::time::sleep_until(stall_at);
        tokio::pin!(timer);
        loop {
            if current_offset > bound() {
                break;
            }
            let flush_at = batch.deadline().unwrap_or(stall_at).min(stall_at);
            timer.as_mut().reset(flush_at);
            let next_chunk = tokio::select! {
                biased;
                reason = stopped() => {
                    connection.hung_up();
                    publish(batch.submit(&sink).await?);
                    return Err(reason);
                }
                _ = &mut timer => {
                    if flush_at < stall_at {
                        publish(batch.submit(&sink).await?);
                        continue;
                    }
                    stream_error = Some("chunk read timed out after 15s".into());
                    break;
                }
                chunk = stream.next() => match chunk {
                    Some(value) => value,
                    None => {
                        whole_body = true;
                        break;
                    }
                }
            };
            stall_at = tokio::time::Instant::now() + stall;

            let chunk = match next_chunk {
                Ok(c) => c,
                Err(e) => {
                    stream_error = Some(e.to_string());
                    break;
                }
            };
            if let Some(limiter) = params.limiter.as_ref() {
                tokio::select! {
                    reason = stopped() => {
                        publish(batch.submit(&sink).await?);
                        return Err(reason);
                    }
                    _ = limiter.acquire(chunk.len()) => {}
                }
            }
            if from_probe {
                while current_offset.saturating_add(chunk.len() as u64) > bound().saturating_add(1) {
                    if let Some((abs_start, abs_end)) = range_scheduler.absorb_next(trackers.index) {
                        range_policy::decision(
                            params.transfer_id(),
                            "range_probe_absorbed",
                            serde_json::json!({"slot": trackers.index, "start": abs_start, "end": abs_end}),
                        );
                    } else {
                        break;
                    }
                }
            }
            let actual_len = trackers.reserve(current_offset, chunk.len() as u64);
            metrics.discarded.fetch_add(chunk.len() as u64 - actual_len, Ordering::Relaxed);
            if actual_len == 0 {
                if trackers.is_absorbed() || current_offset > bound() { break; }
                continue;
            }
            let region = batch.push(&chunk[..actual_len as usize]);
            if let Some(cipher) = transform.as_mut() {
                // Decrypt in place in the batch: no per-chunk copy.
                cipher.seek(current_offset);
                cipher.apply(region);
            }
            html_sniffer.feed(current_offset, region)?;
            if html_sniffer.checked {
                metrics.html_checked.store(true, Ordering::Release);
            }
            current_offset += actual_len;
            metrics.received.fetch_add(actual_len, Ordering::Relaxed);
            pace.add(actual_len);
            if batch.due() {
                publish(batch.submit(&sink).await?);
            }
        }
        drop(stream);
        if !whole_body {
            connection.hung_up();
        }
        // No longer receiving: `give_up` must see only this worker's siblings.
        drop(streaming);
        drop(host_streaming);
        // Whatever arrived before the stream ended (or broke) is written
        // before deciding to retry, so a retry resumes after it.
        publish(batch.submit(&sink).await?);
        let delivered = current_offset.saturating_sub(attempt_start);
        if let Some(error) = stream_error {
            link.record_drop_length(delivered);
            if attempt < params.max_retries {
                tokio::select! {
                    reason = stopped() => return Err(reason),
                    _ = sleep_retry_productive(delivered, None, &mut backoff) => {}
                }
                attempt += 1;
                continue;
            }
            return Err(give_up(error));
        }
        if trackers.is_absorbed() {
            return Ok(current_offset - start);
        }
        // Clean completion of a fault-capped sub-request: immediately issue the
        // next sub-request on the pooled keep-alive socket with zero penalty.
        let expected_stop = bound() + 1;
        let sub_stop = req_end.min(bound()) + 1;
        if whole_body && current_offset >= sub_stop && current_offset < expected_stop {
            continue;
        }
        // Verify: we may have stopped early due to dynamic end truncation
        if current_offset < expected_stop {
            link.record_drop_length(delivered);
            if attempt < params.max_retries {
                tokio::select! {
                    reason = stopped() => return Err(reason),
                    _ = sleep_retry_productive(delivered, None, &mut backoff) => {}
                }
                attempt += 1;
                continue;
            }
            return Err(give_up(format!(
                "range length mismatch: expected up to offset {expected_stop}, got {}",
                current_offset
            )));
        }
        if html_sniffer.finish()? {
            metrics.html_checked.store(true, Ordering::Release);
        }
        return Ok(current_offset - start);
    }
    Err("range retries exhausted".into())
}

struct SingleOutcome {
    bytes: u64,
    sha256: String,
    verified_algorithm: Option<String>,
    verified_digest: Option<String>,
    html_checked: bool,
}

fn finalize_completed_file(part: &Path, destination: &Path, params: &DownloadParams) -> Result<(), String> {
    if params.no_clobber {
        // Atomic create-if-absent even when another process wins the race.
        #[cfg(windows)]
        {
            use std::os::windows::ffi::OsStrExt;
            #[link(name = "kernel32")]
            extern "system" { fn MoveFileW(from: *const u16, to: *const u16) -> i32; }
            let wide = |p: &Path| p.as_os_str().encode_wide().chain(Some(0)).collect::<Vec<_>>();
            // SAFETY: both buffers are NUL-terminated and live through the synchronous call.
            if unsafe { MoveFileW(wide(part).as_ptr(), wide(destination).as_ptr()) } == 0 {
                return Err(format!("cannot publish download: {}", std::io::Error::last_os_error()));
            }
        }
        #[cfg(not(windows))]
        std::fs::hard_link(part, destination).map_err(|e| format!("cannot publish download: {e}"))?;
        #[cfg(not(windows))]
        if let Err(error) = std::fs::remove_file(part) {
            eprintln!("[PART_CLEANUP_FAILED] {error}");
        }
    } else {
        storage::clear_readonly_if_exists(destination);
        checkpoint::replace(part, destination)?;
    }
    if params.mark_of_the_web.unwrap_or(true) {
        let referrer = params.referrer_url.as_deref().or_else(|| {
            params
                .headers
                .iter()
                .find(|(k, _)| k.eq_ignore_ascii_case("referer"))
                .map(|(_, v)| v.as_str())
        });
        if let Err(err) = storage::write_zone_identifier(destination, Some(&params.url), referrer) {
            eprintln!("[MOTW_WRITE_FAILED] {}: {err}", destination.display());
        }
    }
    storage::notify_explorer_dir_updated(destination);
    Ok(())
}

async fn download_single(
    client: &Client,
    params: &DownloadParams,
    request_headers: &HeaderMap,
    destination: &Path,
    initial: Option<reqwest::Response>,
) -> Result<SingleOutcome, String> {
    let part = destination.with_file_name(format!(
        "{}.part",
        destination
            .file_name()
            .and_then(|v| v.to_str())
            .unwrap_or("download")
    ));
    let mut record = stream_record::Record::open(&part)?;
    let result = stream_to_part(client, params, request_headers, destination, &part, &mut record, initial).await;
    match &result {
        Ok(_) => record.finish(),
        Err(_) => record.save(),
    }
    result
}

/// A stopped download goes on from the length of its part, so what is still in memory has to reach it.
async fn keep_arrived(file: &mut tokio::io::BufWriter<File>, record: &mut stream_record::Record) {
    match file.flush().await {
        Ok(()) => record.save(),
        Err(error) => eprintln!("[STREAM_FLUSH_FAILED] {error}; the last bytes are fetched again"),
    }
}

async fn stream_to_part(
    client: &Client,
    params: &DownloadParams,
    request_headers: &HeaderMap,
    destination: &Path,
    part: &Path,
    record: &mut stream_record::Record,
    initial: Option<reqwest::Response>,
) -> Result<SingleOutcome, String> {
    let mut transform = params.transform.as_ref().map(TransformSpec::cipher).transpose()?;
    let mut backoff = Backoff::default();
    // The probe's response streams from byte 0, so it is only usable when
    // there is no partial file to resume.
    let mut initial = initial;
    // One more round than the retries allow, for starting over when the file changed.
    for attempt in 0..=params.max_retries + 1 {
        params.check_control()?;
        let offset = fs::metadata(&part).await.map(|v| v.len()).unwrap_or(0);
        let prefetched = initial.take();
        if prefetched.is_some() && offset > 0 {
            eprintln!("[PROBE_STREAM_DISCARDED] resuming single stream at {offset}; probe started at 0");
        }
        let response = if let Some(response) = prefetched.filter(|_| offset == 0) {
            response
        } else {
            let mut request = client.get(&params.url).headers(request_headers.clone());
            if offset > 0 {
                request = request
                    .header(reqwest::header::ACCEPT_ENCODING, "identity")
                    .header(reqwest::header::RANGE, format!("bytes={offset}-"));
                if let Some(tag) = record.if_range() {
                    request = request.header(reqwest::header::IF_RANGE, tag);
                }
            }
            match params.interruptible(request.send()).await? {
                Ok(response) => response,
                Err(error) if attempt < params.max_retries => {
                    eprintln!("stream attempt {attempt} failed: {}", describe_error(&error));
                    params.interruptible(sleep_retry(None, &mut backoff)).await?;
                    continue;
                }
                Err(error) => return Err(describe_error(&error)),
            }
        };
        if response.status().as_u16() == 509 {
            return Err(structured_error(response, params).await);
        }
        if response.status() == StatusCode::TOO_MANY_REQUESTS
            || response.status() == StatusCode::FORBIDDEN
            || response.status().is_server_error()
        {
            if attempt == params.max_retries {
                return Err(structured_error(response, params).await);
            }
            params.interruptible(sleep_retry(Some(&response), &mut backoff)).await?;
            continue;
        }
        if offset > 0 && response.status() == StatusCode::RANGE_NOT_SATISFIABLE {
            eprintln!(
                "[STREAM_416_RESTART] stale partial ({offset}B) received HTTP 416; discarding and restarting from byte 0"
            );
            record.discard()?;
            record.begin(None, None);
            if attempt <= params.max_retries {
                continue;
            }
            return Err(structured_error(response, params).await);
        }
        if !response.status().is_success() && response.status() != StatusCode::PARTIAL_CONTENT {
            return Err(structured_error(response, params).await);
        }
        let resumed = offset > 0 && response.status() == StatusCode::PARTIAL_CONTENT;
        if rejects_html_response(params, response.headers().get(reqwest::header::CONTENT_TYPE).and_then(|v| v.to_str().ok())) {
            let chunk = response.bytes().await.unwrap_or_default();
            let text = String::from_utf8_lossy(&chunk);
            let msg = extract_html_error_message(&text).unwrap_or_else(|| "provider returned an HTML error page instead of a file".into());
            return Err(msg);
        }
        let response_encoding = http_guards::unexpected_content_encoding(response.headers());
        let dest_lower = destination
            .file_name()
            .and_then(|n| n.to_str())
            .map(|n| n.to_ascii_lowercase())
            .unwrap_or_default();
        let dest_looks_gzipped =
            dest_lower.ends_with(".gz") || dest_lower.ends_with(".tgz") || dest_lower.ends_with(".gzip");
        let mut gzip_decoder: Option<flate2::write::GzDecoder<Vec<u8>>> = None;
        if let Some(ref enc) = response_encoding {
            if resumed {
                eprintln!(
                    "[STREAM_ENCODING_RESTART] resumed response carried Content-Encoding: {enc}; discarding partial and restarting from byte 0"
                );
                record.discard()?;
                record.begin(None, None);
                continue;
            }
            if matches!(enc.as_str(), "gzip" | "x-gzip") && !dest_looks_gzipped {
                eprintln!(
                    "[STREAM_GZIP_DECODE] transparently decoding Content-Encoding: {enc} into {}",
                    destination.display()
                );
                gzip_decoder = Some(flate2::write::GzDecoder::new(Vec::new()));
            } else if !dest_looks_gzipped {
                return Err(format!("unsupported Content-Encoding '{enc}' on file download"));
            }
        }
        if resumed {
            let content_range = response
                .headers()
                .get(reqwest::header::CONTENT_RANGE)
                .and_then(|v| v.to_str().ok())
                .unwrap_or_default();
            if !content_range.starts_with(&format!("bytes {offset}-")) {
                return Err("invalid Content-Range for resumed download".into());
            }
            if !record.continues(content_range_total(response.headers()), &file_version(response.headers())) {
                eprintln!("[STREAM_RESTART] the file changed on the server since {offset} bytes were saved; starting over");
                record.discard()?;
                continue;
            }
        } else {
            let size = if gzip_decoder.is_some() {
                None
            } else {
                content_range_total(response.headers()).or(response.content_length())
            };
            record.begin(size, file_version(response.headers()));
        }
        let raw_file = if resumed {
            OpenOptions::new()
                .create(true)
                .append(true)
                .open(&part)
                .await
                .map_err(|e| e.to_string())?
        } else {
            File::create(&part).await.map_err(|e| e.to_string())?
        };
        let mut file = tokio::io::BufWriter::with_capacity(writer::BATCH, raw_file);
        let wire_expected = if gzip_decoder.is_some() {
            response.content_length()
        } else {
            None
        };
        let mut wire_total: u64 = 0;
        let effective_size = if gzip_decoder.is_some() {
            None
        } else if params.skip_probe_active {
            response.content_length().or(params.size)
        } else {
            params.size.or_else(|| {
                if resumed {
                    response.content_length().map(|rem| offset + rem)
                } else {
                    response.content_length()
                }
            })
        };
        let mut total = if resumed { offset } else { 0 };
        let attempt_start = total;
        let mut html_sniffer = HtmlPrefixSniffer::new(params, !resumed);
        let expected_algo = match params.checksum.as_deref() {
            Some(value) => Some(checksum::split(value)?.0),
            None => None,
        };
        // Hash fresh sequential streams in flight so verified transfers never
        // re-read the file from disk after writing.
        let mut live_hasher = if !resumed && expected_algo.is_some() {
            Some(checksum::MultiHasher::new(expected_algo))
        } else {
            None
        };
        let mut stream = response.bytes_stream();
        let mut stream_error = None;
        let mut last_report = Instant::now();
        let stall = Duration::from_secs(15);
        let timer = tokio::time::sleep(stall);
        tokio::pin!(timer);
        loop {
            timer.as_mut().reset(tokio::time::Instant::now() + stall);
            let next_chunk = tokio::select! {
                biased;
                reason = params.stopped() => {
                    keep_arrived(&mut file, record).await;
                    return Err(reason);
                }
                _ = &mut timer => {
                    let reached_known_size = effective_size
                        .map(|expected| total >= expected)
                        .unwrap_or(false);
                    if reached_known_size {
                        // EOF-04: Treat an idle keepalive socket as EOF after meaningful
                        // progress, or once the known response size has been received.
                        break;
                    } else {
                        stream_error = Some("chunk read timed out after 15s".into());
                        break;
                    }
                }
                chunk = stream.next() => match chunk {
                    Some(value) => value,
                    None => {
                        // True socket EOF reached (EOF-01)
                        break;
                    }
                }
            };

            match next_chunk {
                Ok(chunk) => {
                    if chunk.is_empty() {
                        // Empty byte slice EOF (EOF-01)
                        break;
                    }
                    let allowed = match (params.check_control(), params.limiter.as_ref()) {
                        (Ok(()), Some(limiter)) => params.interruptible(limiter.acquire(chunk.len())).await.map(drop),
                        (control, _) => control,
                    };
                    if let Err(reason) = allowed {
                        keep_arrived(&mut file, record).await;
                        return Err(reason);
                    }
                    wire_total += chunk.len() as u64;
                    let decoded_buf: Option<Vec<u8>> = if let Some(dec) = gzip_decoder.as_mut() {
                        use std::io::Write as _;
                        if let Err(err) = dec.write_all(&chunk) {
                            stream_error = Some(format!("gzip decode error: {err}"));
                            break;
                        }
                        Some(std::mem::take(dec.get_mut()))
                    } else {
                        None
                    };
                    let payload: &[u8] = decoded_buf.as_deref().unwrap_or(&chunk);
                    if !payload.is_empty() {
                        if let Some(cipher) = transform.as_mut() {
                            let mut plain = payload.to_vec();
                            cipher.seek(total);
                            cipher.apply(&mut plain);
                            html_sniffer.feed(total, &plain)?;
                            if let Some(hasher) = live_hasher.as_mut() {
                                hasher.update(&plain);
                            }
                            file.write_all(&plain).await.map_err(|e| e.to_string())?;
                        } else {
                            html_sniffer.feed(total, payload)?;
                            if let Some(hasher) = live_hasher.as_mut() {
                                hasher.update(payload);
                            }
                            file.write_all(payload).await.map_err(|e| e.to_string())?;
                        }
                        total += payload.len() as u64;
                    }
                    if last_report.elapsed() >= Duration::from_millis(250) {
                        let reported = effective_size.map(|s| total.min(s)).unwrap_or(total);
                        emit_progress(params.transfer_id(), reported, effective_size);
                        record.save();
                        last_report = Instant::now();
                    }
                    if let Some(expected) = effective_size {
                        if total >= expected {
                            break;
                        }
                    }
                }
                Err(error) => {
                    stream_error = Some(error.to_string());
                    break;
                }
            }
        }
        drop(stream); // EOF-02: close the keepalive response before flushing/renaming
        if stream_error.is_none() {
            if let Some(dec) = gzip_decoder.take() {
                if let Some(expected_wire) = wire_expected {
                    if wire_total != expected_wire {
                        stream_error = Some(format!(
                            "gzip wire size mismatch: expected {expected_wire}, got {wire_total}"
                        ));
                    }
                }
                if stream_error.is_none() {
                    match dec.finish() {
                        Ok(tail) => {
                            if !tail.is_empty() {
                                if let Some(cipher) = transform.as_mut() {
                                    let mut plain = tail;
                                    cipher.seek(total);
                                    cipher.apply(&mut plain);
                                    html_sniffer.feed(total, &plain)?;
                                    if let Some(hasher) = live_hasher.as_mut() {
                                        hasher.update(&plain);
                                    }
                                    file.write_all(&plain).await.map_err(|e| e.to_string())?;
                                    total += plain.len() as u64;
                                } else {
                                    html_sniffer.feed(total, &tail)?;
                                    if let Some(hasher) = live_hasher.as_mut() {
                                        hasher.update(&tail);
                                    }
                                    file.write_all(&tail).await.map_err(|e| e.to_string())?;
                                    total += tail.len() as u64;
                                }
                            }
                        }
                        Err(err) => {
                            stream_error = Some(format!("gzip stream truncated or corrupt: {err}"));
                        }
                    }
                }
            }
        }
        let final_total = effective_size.unwrap_or(total);
        emit_progress(params.transfer_id(), total, Some(final_total));
        file.flush().await.map_err(|e| e.to_string())?;
        drop(file); // EOF-02: explicitly close file descriptor immediately
        let delivered = total.saturating_sub(attempt_start);
        if let Some(error) = stream_error {
            if attempt < params.max_retries {
                params
                    .interruptible(sleep_retry_productive(delivered, None, &mut backoff))
                    .await?;
                continue;
            }
            return Err(format!("RETRYABLE:body_read_error: {error}"));
        }
        if let Some(expected) = effective_size {
            if total != expected {
                if attempt < params.max_retries {
                    params
                        .interruptible(sleep_retry_productive(delivered, None, &mut backoff))
                        .await?;
                    continue;
                }
                return Err(format!("RETRYABLE:size_mismatch: expected {expected}, got {total}"));
            }
        }
        let html_checked = html_sniffer.finish()?;
        let (sha256, verified_algorithm, verified_digest) = if params.checksum.is_some() {
            let (sha256, comparable) = if let Some(hasher) = live_hasher {
                hasher.finish()
            } else {
                let (_, sha256, comparable) = hash_file(&part, params.checksum.as_deref()).await?;
                (sha256, comparable)
            };
            if !checksum::matches(params.checksum.as_deref(), &comparable) {
                eprintln!(
                    "[CHECKSUM_MISMATCH_DISCARD] removing corrupted partial {} so retries start fresh",
                    part.display()
                );
                let _ = record.discard();
                record.begin(None, None);
                return Err("download checksum mismatch".into());
            }
            (sha256, expected_algo.map(|a| a.name().to_string()), Some(comparable))
        } else {
            let actual = fs::metadata(&part).await.map_err(|e| e.to_string())?.len();
            if let Some(expected) = effective_size {
                if actual != expected {
                    return Err(format!("size mismatch: expected {expected}, got {actual}"));
                }
            }
            (String::new(), None, None)
        };
        finalize_completed_file(&part, destination, params)?;
        return Ok(SingleOutcome {
            bytes: total,
            sha256,
            verified_algorithm,
            verified_digest,
            html_checked,
        });
    }
    Err("single-stream retries exhausted".into())
}

/// Hash a finished file, returning `(bytes, sha256, digest_to_compare)`.
///
/// The comparison digest uses whatever algorithm the expected checksum names,
/// while sha256 is always reported so the engine keeps one stable identity for
/// the artifact.
async fn hash_file(path: &Path, expected: Option<&str>) -> Result<(u64, String, String), String> {
    let algorithm = match expected {
        Some(value) => Some(checksum::split(value)?.0),
        None => None,
    };
    let mut file = File::open(path).await.map_err(|e| e.to_string())?;
    let mut hasher = checksum::MultiHasher::new(algorithm);
    let mut bytes = 0_u64;
    let mut buffer = vec![0_u8; 1024 * 1024];
    loop {
        let read = file.read(&mut buffer).await.map_err(|e| e.to_string())?;
        if read == 0 {
            break;
        }
        hasher.update(&buffer[..read]);
        bytes += read as u64;
    }
    let (sha256, comparable) = hasher.finish();
    Ok((bytes, sha256, comparable))
}

/// Saved bytes worth asking the host about ranges again before discarding them.
const RANGE_RECHECK_BYTES: u64 = 16 * 1024 * 1024;
const MAX_RANGE_RECHECKS: u32 = 2;

/// Whether to probe again instead of discarding `saved` bytes: one server of a
/// pool can ignore ranges that the others honour.
async fn recheck_ranges(params: &DownloadParams, saved: u64, tried: &mut u32) -> Result<bool, String> {
    let again = saved >= RANGE_RECHECK_BYTES && *tried < MAX_RANGE_RECHECKS;
    range_policy::decision(
        params.transfer_id(),
        if again { "range_support_recheck" } else { "range_partial_discarded" },
        serde_json::json!({ "saved": saved, "rechecks": *tried }),
    );
    if again {
        *tried += 1;
        params.interruptible(tokio::time::sleep(Duration::from_secs(u64::from(*tried)))).await?;
    }
    Ok(again)
}

async fn remove_segmented_partial(journal: &Path, part: &Path) -> Result<(), String> {
    for stale in [journal, part] {
        if let Err(error) = fs::remove_file(stale).await {
            if error.kind() != io::ErrorKind::NotFound {
                return Err(format!("could not remove segmented fallback state: {error}"));
            }
        }
    }
    Ok(())
}

async fn download(
    client: Client,
    pool: &session::ClientPool,
    mut params: DownloadParams,
    shared: &Shared,
) -> Result<DownloadResult, String> {
    if let Some(value) = params.checksum.as_deref() {
        checksum::split(value)?;
    }
    let destination = storage::long_path(&safe_destination(&params.root, &params.relative_path)?);
    if params.no_clobber && http_guards::is_windows_reserved_name(&params.relative_path) {
        return Err("reserved destination filename".into());
    }
    if params.no_clobber && destination.symlink_metadata().is_ok() {
        return Err("destination already exists".into());
    }
    let disk_kind = storage::detect_disk_kind(&destination);
    let disk_cap = storage::recommended_max_connections(disk_kind);
    range_policy::decision(
        params.transfer_id(),
        "storage_disk_detected",
        serde_json::json!({
            "disk_kind": disk_kind.as_str(),
            "recommended_max_connections": disk_cap,
            "requested_segments": params.max_segments,
            "override": params.storage_concurrency_override,
        }),
    );
    if let Some(limit) = disk_cap {
        if params.max_segments > limit {
            if params.storage_concurrency_override {
                range_policy::decision(
                    params.transfer_id(),
                    "storage_concurrency_override",
                    serde_json::json!({
                        "disk_kind": disk_kind.as_str(),
                        "requested_segments": params.max_segments,
                        "recommended_max_connections": limit,
                    }),
                );
            } else {
                let requested = params.max_segments;
                params.max_segments = limit;
                range_policy::decision(
                    params.transfer_id(),
                    "storage_concurrency_clamped",
                    serde_json::json!({
                        "disk_kind": disk_kind.as_str(),
                        "requested_segments": requested,
                        "clamped_segments": limit,
                    }),
                );
            }
        }
    }
    // Segmented downloads write to a ".part" sibling and are atomically promoted
    // to the final path only after every range completes and the payload is
    // verified. This prevents a cancelled/preallocated sparse file from ever
    // being mistaken for a completed artifact on a later attempt.
    let part_path = destination.with_file_name(format!(
        "{}.part",
        destination
            .file_name()
            .and_then(|v| v.to_str())
            .unwrap_or("download")
    ));
    if !params.url.starts_with("http://") && !params.url.starts_with("https://") {
        return Err(
            "transfer-core currently supports HTTP(S); the Python transport handles FTP".into(),
        );
    }
    if !params.headers.is_empty()
        && params
            .headers
            .keys()
            .any(|key| key.eq_ignore_ascii_case("host"))
    {
        return Err("custom Host headers are not allowed".into());
    }
    let request_headers = Arc::new(headers(&params.headers)?);
    if let Some(parent) = destination.parent() {
        fs::create_dir_all(parent)
            .await
            .map_err(|e| e.to_string())?;
    }
    if let Some(rate) = params.bandwidth_bytes_per_second {
        shared.limiter.set_rate(rate);
    }
    params.limiter = Some(shared.transfer_limiters.for_transfer(
        shared.limiter.clone(),
        params.transfer_id.as_deref(),
        params.transfer_bandwidth_bytes_per_second,
    ));
    let url = reqwest::Url::parse(&params.url).map_err(|_| "invalid transfer URL")?;
    let admission = (params.planner_mode != planner::Mode::Static).then(|| {
        let scope = range_budget::Scope::new(&url, params.planner_route.clone(), params.proxy.clone());
        shared.budget.register(
            scope, params.planner_mode,
            params.planner_global_limit.unwrap_or(range_budget::GLOBAL_LIMIT),
            params.planner_origin_limit.unwrap_or(range_budget::ORIGIN_LIMIT),
            params.planner_priority,
        )
    });
    let _primary = match &admission {
        Some(job) if params.planner_mode == planner::Mode::Adaptive => {
            Some(params.interruptible(job.primary()).await?)
        }
        _ => None,
    };
    let scope_of = |url: &reqwest::Url| {
        range_budget::Scope::new(url, params.planner_route.clone(), params.proxy.clone())
    };
    let journal_path = part_path.with_extension("part.ranges.json");
    let mut allow_skip_probe = true;
    let mut range_rechecks = 0;

    loop {
        let mut link = hosts::Link::new(shared.hosts.clone(), scope_of(&url));
        let mut opened = params.interruptible(link.first()).await?;

        const BATCH_SINGLE_STREAM_MAX_BYTES: u64 = 32 * 1024 * 1024;
        const BATCH_SMALL_FILE_MAX_BYTES: u64 = 16 * 1024 * 1024;
        let queued_files = params.origin_queue_files.unwrap_or(0);
        let upfront_files = link.active_transfers().saturating_add(1).max(queued_files);
        let upfront_single_https = url.scheme() == "https"
            && params.size.is_some_and(|s| {
                s <= params.min_segment_size
                    || (upfront_files >= 3 && s <= BATCH_SMALL_FILE_MAX_BYTES)
                    || (upfront_files >= 2
                        && s <= BATCH_SINGLE_STREAM_MAX_BYTES
                        && params.max_segments / upfront_files <= 1)
            });
        let probe_client = if upfront_single_https {
            pool.get_h2(params.proxy.as_deref()).unwrap_or_else(|_| client.clone())
        } else {
            client.clone()
        };

        let probe_started = Instant::now();
        let has_partial_state = part_path.exists() || journal_path.exists();
        let skip_decision = if allow_skip_probe {
            evaluate_skip_probe(params.known_size, params.known_accept_ranges, has_partial_state)
        } else {
            SkipProbeDecision::Disqualified {
                reason: "fallback_retry",
            }
        };
        let mut probe = match skip_decision {
            SkipProbeDecision::Use { size } => {
                params.skip_probe_active = true;
                range_policy::decision(
                    params.transfer_id(),
                    "skip_probe_used",
                    serde_json::json!({
                        "known_size": size,
                        "known_accept_ranges": true,
                    }),
                );
                Probe {
                    size: Some(size),
                    ranges: true,
                    validator: None,
                    stream: None,
                    discovered_max_range_bytes: None,
                    server_digests: Vec::new(),
                    content_encoding: None,
                }
            }
            SkipProbeDecision::Disqualified { reason } => {
                params.skip_probe_active = false;
                range_policy::decision(
                    params.transfer_id(),
                    "skip_probe_disqualified",
                    serde_json::json!({
                        "reason": reason,
                        "known_size": params.known_size,
                        "known_accept_ranges": params.known_accept_ranges,
                    }),
                );
                probe(&probe_client, &params, &request_headers).await?
            }
        };
        // The payload's own host, after any redirect: that is whose limits apply.
        let payload_scope = scope_of(probe.stream.as_ref().map_or(&url, |response| response.url()));
        if !link.covers(&payload_scope) {
            link = hosts::Link::new(shared.hosts.clone(), payload_scope);
            opened = link.open(true).ok_or("host connection unavailable")?;
        }
        let _transfer_guard = link.enter_transfer();
        let setup = probe_started.elapsed();
        let redirected = probe.stream.as_ref().is_some_and(|r| r.url().origin() != url.origin());
        let probe_stream = probe.stream.take();
        if let Some(cap) = probe.discovered_max_range_bytes {
            params.max_range_bytes = Some(params.max_range_bytes.map_or(cap, |prev| prev.min(cap)));
        }
        // The transport probe is authoritative. Provider page metadata is often a
        // rounded display value (for example 2 GiB for a 2,000 MiB object).
        params.size = probe.size.or(params.size);
        let server_digests = probe.server_digests;
        if !server_digests.is_empty() {
            range_policy::decision(
                params.transfer_id(),
                "server_digest_hints",
                serde_json::json!({
                    "count": server_digests.len(),
                    "headers": server_digests.iter().map(|d| d.header).collect::<Vec<_>>(),
                    "authoritative": server_digests.iter().any(|d| d.origin.is_authoritative()),
                }),
            );
        }
        if let Some(ref enc) = probe.content_encoding {
            range_policy::decision(
                params.transfer_id(),
                "unexpected_content_encoding",
                serde_json::json!({ "encoding": enc, "ranges_disabled": true }),
            );
        }
        if let Some(size) = probe.size {
            if size == 0 {
                return Err("remote file is empty".into());
            }
        }
        let saved = checkpoint::Journal::saved_bytes(&journal_path);
        if saved > 0 && (probe.size.is_none() || !probe.ranges) {
            // A single stream cannot continue a segmented partial.
            if recheck_ranges(&params, saved, &mut range_rechecks).await? {
                continue;
            }
            remove_segmented_partial(&journal_path, &part_path).await?;
        }
        if let Some(existing_size) = fs::metadata(&destination)
            .await
            .ok()
            .map(|value| value.len())
        {
            if Some(existing_size) == probe.size {
                if params.checksum.is_some() {
                    let algo = params.checksum.as_deref().and_then(|v| checksum::split(v).ok()).map(|(a, _)| a.name().to_string());
                    let (bytes, sha256, comparable) = hash_file(&destination, params.checksum.as_deref()).await?;
                    if checksum::matches(params.checksum.as_deref(), &comparable) {
                        return Ok(DownloadResult {
                            path: destination.display().to_string(),
                            bytes,
                            sha256,
                            segments: 0,
                            verified_algorithm: algo,
                            verified_digest: Some(comparable),
                            html_checked: false,
                        });
                    }
                } else {
                    return Ok(DownloadResult {
                        path: destination.display().to_string(),
                        bytes: existing_size,
                        sha256: String::new(),
                        segments: 0,
                        verified_algorithm: None,
                        verified_digest: None,
                        html_checked: false,
                    });
                }
            }
        }
        let Some(size) = probe.size else {
            let single = download_single(&probe_client, &params, &request_headers, &destination, probe_stream).await?;
            let actual = fs::metadata(&destination).await.map_err(|e| e.to_string())?.len();
            return Ok(DownloadResult {
                path: destination.display().to_string(),
                bytes: actual.max(single.bytes),
                sha256: single.sha256,
                segments: 1,
                verified_algorithm: single.verified_algorithm,
                verified_digest: single.verified_digest,
                html_checked: single.html_checked,
            });
        };
        let active_transfers = link.active_transfers();
        let effective_files = active_transfers.max(queued_files).max(1);
        let queued_bytes = params.origin_queue_bytes.unwrap_or(0);
        let batch_saturated = (effective_files >= 3 && size <= BATCH_SMALL_FILE_MAX_BYTES)
            || (effective_files >= 2
                && size <= BATCH_SINGLE_STREAM_MAX_BYTES
                && (params.max_segments / effective_files <= 1 || queued_bytes > size.saturating_mul(2)));
        // Continue a partial the way it was started, or its progress is lost.
        let partial = stream_record::partial(&part_path);
        let keep_stream = partial == stream_record::Partial::Stream && size <= BATCH_SINGLE_STREAM_MAX_BYTES;
        let use_ranges = probe.ranges
            && !keep_stream
            && (partial == stream_record::Partial::Segmented
                || saved > 0
                || params.max_range_bytes.is_some_and(|n| n > 0)
                || (size > params.min_segment_size && !batch_saturated));
        if batch_saturated && probe.ranges && size > params.min_segment_size {
            range_policy::decision(
                params.transfer_id(),
                "range_batch_single_stream",
                serde_json::json!({
                    "active_transfers": active_transfers,
                    "origin_queue_files": queued_files,
                    "origin_queue_bytes": queued_bytes,
                    "size": size,
                    "max_segments": params.max_segments,
                }),
            );
        }
        if !use_ranges {
            let single = download_single(&probe_client, &params, &request_headers, &destination, probe_stream).await?;
            if single.bytes != size && probe.content_encoding.is_none() {
                if params.skip_probe_active {
                    eprintln!(
                        "[SKIP_PROBE_FALLBACK] single-stream actual size {} disagreed with known_size {}",
                        single.bytes, size
                    );
                    range_policy::decision(
                        params.transfer_id(),
                        "skip_probe_fallback",
                        serde_json::json!({
                            "reason": "single_stream_size_mismatch",
                            "known_size": size,
                            "actual_size": single.bytes,
                        }),
                    );
                } else {
                    return Err(format!("size mismatch: expected {size}, got {}", single.bytes));
                }
            }
            return Ok(DownloadResult {
                path: destination.display().to_string(),
                bytes: single.bytes,
                sha256: single.sha256,
                segments: 1,
                verified_algorithm: single.verified_algorithm,
                verified_digest: single.verified_digest,
                html_checked: single.html_checked,
            });
        }
        let cap = link.cap();
        let (dest_file, unbuffered, allocated_size) =
            writer::open_part_file(&part_path, size, params.transfer_id())?;
        let version = checkpoint::FileVersion::default();
        if !params.skip_probe_active {
            let _ = version.set(probe.validator.clone());
        }
        let identity = checkpoint::strong(&probe.validator)
            .or(params.checksum.as_ref())
            .map(|v| format!("{size}:{v}"))
            .unwrap_or_else(|| format!("{size}:{}", params.relative_path));
        let journal = checkpoint::Journal::open(journal_path.clone(), &dest_file, size, identity)
            .follow(version.clone());
        let preexisting_journal = journal.completed() > 0;
        let remaining = size.saturating_sub(journal.completed());
        let worthwhile = remaining.div_ceil(MIN_INITIAL_RANGE).max(1) as usize;
        let fair = if effective_files >= 2 && size <= BATCH_SINGLE_STREAM_MAX_BYTES {
            (params.max_segments / effective_files).max(1)
        } else {
            params.max_segments.max(1)
        };
        let count = params.max_segments.max(1).min(worthwhile).min(fair);
        let learned_width = link.optimal_width();
        let host_limit = hosts::SHARED_LIMIT.max(params.max_segments);
        let opening = count
            .min(cap.unwrap_or(count))
            .min(link.share(host_limit))
            .min(learned_width.unwrap_or(count));
        if opening < count {
            range_policy::decision(params.transfer_id(), "range_host_cap_applied", serde_json::json!({
                "cap": cap, "learned_width": learned_width, "requested": count, "opening": opening
            }));
        }
        let trusted_identity = probe.validator.as_ref().is_some_and(|tag| tag.starts_with('"'))
            || params.checksum.is_some();
        let limited = params.limited() || redirected || !trusted_identity;
        let policy = range_policy::Policy::new(remaining, setup, count, limited);
        let width = if params.planner_mode == planner::Mode::Adaptive {
            if limited {
                range_policy::decision(params.transfer_id(), "range_exploration_disabled", serde_json::json!({
                    "rate_limited": params.limited(), "redirect": redirected, "missing_identity": !trusted_identity
                }));
            }
            admission.as_ref().map_or(1, |job| {
                job.observe(remaining, policy.ceiling, policy.flow_rate, policy.shared_rate).0
            })
        } else { opening };
        let pending = journal.pending(width);
        dest_file
            .set_len(allocated_size)
            .map_err(|e| format!("failed to set destination file length to {allocated_size}: {e}"))?;
        let hold = writer::Hold::new();
        let (writer_tx, writer_rx) = writer::Sink::new(hold.clone());
        let writer_transfer_id = params.transfer_id.clone();
        let writer_hold = hold.clone();
        let writer_part_path = part_path.clone();
        let writer_thread = std::thread::spawn(move || {
            writer::run_disk_writer(
                dest_file,
                writer_part_path,
                unbuffered,
                allocated_size,
                journal,
                writer_rx,
                writer_hold,
                size,
                writer_transfer_id,
            )
        });

        let ranges::Outcome {
            segments: total_segments,
            fallback: unexpected_200,
            error: range_error,
            html_checked,
        } = ranges::Run {
            client: &client,
            params: &params,
            request_headers: request_headers.clone(),
            total_size: size,
            fresh_start: !preexisting_journal,
            pending,
            version,
            initial: probe_stream,
            sink: writer_tx,
            hold: &hold,
            admission: admission.as_ref(),
            policy,
            static_width: count,
            link,
            host_limit,
            opened,
        }
        .execute()
        .await;
        // A failed disk operation can close the channel and cause a secondary
        // range error. Never mask it, or discard the partial on a fallback.
        let coverage = tokio::task::spawn_blocking(move || {
            writer_thread
                .join()
                .map_err(|_| "disk writer actor thread panicked".to_string())
                .and_then(|result| result)
        })
        .await
        .map_err(|e| e.to_string())??;
        let (stalls, stalled_ms) = hold.stalls();
        if stalls > 0 {
            eprintln!("[DISK_HELD] {stalls} waits for the disk, {stalled_ms} ms in total; the hold was full");
        }

        let skip_probe_fallback_reason = if params.skip_probe_active {
            if unexpected_200 {
                Some("unexpected_200".to_string())
            } else {
                range_error
                    .as_deref()
                    .and_then(|err| err.strip_prefix(SKIP_PROBE_FALLBACK_PREFIX))
                    .map(str::to_owned)
            }
        } else {
            None
        };
        if let Some(reason) = skip_probe_fallback_reason {
            eprintln!("[SKIP_PROBE_FALLBACK] falling back to probed execution: {reason}");
            range_policy::decision(
                params.transfer_id(),
                "skip_probe_fallback",
                serde_json::json!({
                    "reason": reason,
                    "known_size": params.known_size,
                    "known_accept_ranges": params.known_accept_ranges,
                }),
            );
            for stale in [&journal_path, &part_path] {
                if let Err(error) = fs::remove_file(stale).await {
                    if error.kind() != io::ErrorKind::NotFound {
                        return Err(format!("could not remove skip-probe fallback state: {error}"));
                    }
                }
            }
            params.skip_probe_active = false;
            params.size = None;
            params.known_size = None;
            params.known_accept_ranges = None;
            allow_skip_probe = false;
            continue;
        }

        if unexpected_200 {
            let saved = checkpoint::Journal::saved_bytes(&journal_path);
            if recheck_ranges(&params, saved, &mut range_rechecks).await? {
                continue;
            }
            // The single-stream fallback manages its own ".part" resume state.
            remove_segmented_partial(&journal_path, &part_path).await?;
            let single = download_single(&client, &params, &request_headers, &destination, None).await?;
            let actual = fs::metadata(&destination).await.map_err(|e| e.to_string())?.len();
            return Ok(DownloadResult {
                path: destination.display().to_string(),
                bytes: actual.max(single.bytes),
                sha256: single.sha256,
                segments: 1,
                verified_algorithm: single.verified_algorithm,
                verified_digest: single.verified_digest,
                html_checked: single.html_checked,
            });
        }

        if let Some(err) = range_error {
            return Err(err);
        }
        let writer::Coverage::Complete { journal_written } = coverage else {
            return Err("incomplete durable range coverage".into());
        };
        params.check_control()?;
        let temporary = destination.with_extension("transfer-parts");
        if temporary.exists() {
            fs::remove_dir_all(&temporary).await.ok();
        }
        let (bytes, digest, verified_algorithm, verified_digest) = if params.checksum.is_some() {
            let algo = params.checksum.as_deref().and_then(|v| checksum::split(v).ok()).map(|(a, _)| a.name().to_string());
            let (bytes, sha256, comparable) = hash_file(&part_path, params.checksum.as_deref()).await?;
            if bytes != size {
                return Err(format!(
                    "downloaded size mismatch: expected {size}, got {bytes}"
                ));
            }
            if !checksum::matches(params.checksum.as_deref(), &comparable) {
                eprintln!(
                    "[CHECKSUM_MISMATCH_DISCARD] removing corrupted segmented partial {} so retries start fresh",
                    part_path.display()
                );
                let _ = fs::remove_file(&part_path).await;
                let _ = fs::remove_file(&journal_path).await;
                return Err("download checksum mismatch".into());
            }
            for hint in &server_digests {
                if hint.algorithm == checksum::Algorithm::Sha256
                    && !sha256.eq_ignore_ascii_case(&hint.hex)
                    && !hint.origin.is_authoritative()
                {
                    eprintln!(
                        "[SERVER_DIGEST_MISMATCH] non-authoritative {} ({}) disagreed with computed sha256",
                        hint.header, hint.algorithm.name()
                    );
                }
            }
            (bytes, sha256, algo, Some(comparable))
        } else {
            let bytes = fs::metadata(&part_path)
                .await
                .map_err(|e| e.to_string())?
                .len();
            if bytes != size {
                return Err(format!(
                    "downloaded size mismatch: expected {size}, got {bytes}"
                ));
            }
            (bytes, String::new(), None, None)
        };
        finalize_completed_file(&part_path, &destination, &params)?;
        if journal_written || has_partial_state {
            // The .tmp is left when an earlier helper was stopped during a save.
            for stale in [journal_path.clone(), journal_path.with_extension("json.tmp")] {
                if let Err(error) = fs::remove_file(&stale).await {
                    if error.kind() != io::ErrorKind::NotFound {
                        eprintln!("[CHECKPOINT_CLEANUP] {}: {error}", stale.display());
                    }
                }
            }
        }
        return Ok(DownloadResult {
            path: destination.display().to_string(),
            bytes,
            sha256: digest,
            segments: total_segments,
            verified_algorithm,
            verified_digest,
            html_checked,
        });
    }
}

/// Run one download, registered so it can be paused or cancelled while it runs.
async fn dispatch(
    request: RpcRequest,
    pool: Arc<session::ClientPool>,
    control: Option<Arc<session::TransferControl>>,
    shared: Arc<Shared>,
) -> RpcResponse<DownloadResult> {
    let mut params = match serde_json::from_value::<DownloadParams>(request.params) {
        Ok(params) => params,
        Err(error) => {
            return RpcResponse {
                jsonrpc: "2.0",
                id: request.id,
                result: None,
                error: Some(RpcError {
                    code: "INVALID_PARAMS".into(),
                    message: error.to_string(),
                }),
            }
        }
    };
    let client = match pool.get(params.proxy.as_deref()) {
        Ok(client) => client,
        Err(message) => {
            return RpcResponse {
                jsonrpc: "2.0",
                id: request.id,
                result: None,
                error: Some(RpcError {
                    code: "ROUTE_UNUSABLE".into(),
                    message,
                }),
            }
        }
    };
    params.control = control;
    let outcome = download(client, &pool, params, &shared).await;
    match outcome {
        Ok(result) => RpcResponse {
            jsonrpc: "2.0",
            id: request.id,
            result: Some(result),
            error: None,
        },
        Err(message) => {
            let code = if message == session::PAUSED_MESSAGE {
                "PAUSED"
            } else if message == session::CANCELED_MESSAGE {
                "CANCELED"
            } else if message.starts_with("THROTTLED:") {
                "THROTTLED"
            } else if message.starts_with("RETRYABLE:") {
                "RETRYABLE"
            } else if message.starts_with("AUTH:") {
                "AUTH"
            } else {
                "TRANSFER_FAILED"
            };
            RpcResponse {
                jsonrpc: "2.0",
                id: request.id,
                result: None,
                error: Some(RpcError {
                    code: code.into(),
                    message,
                }),
            }
        }
    }
}

fn error_response(id: serde_json::Value, code: &str, message: &str) -> serde_json::Value {
    serde_json::json!({
        "jsonrpc": "2.0",
        "id": id,
        "error": {"code": code, "message": message},
    })
}

async fn tunnel_request(
    tunnels: &tunnel::Tunnels,
    method: &str,
    params: &serde_json::Value,
) -> Result<serde_json::Value, String> {
    let id = params.get("tunnel_id").and_then(serde_json::Value::as_str).unwrap_or_default();
    match method {
        "tunnel_start" => {
            if id.is_empty() {
                return Err("tunnel_id is required".into());
            }
            let config: tunnel::TunnelConfig = serde_json::from_value(params.get("config").cloned().unwrap_or_default())
                .map_err(|e| format!("tunnel config: {e}"))?;
            tunnels.start(id, config).await
        }
        "tunnel_stop" => Ok(serde_json::json!({"stopped": tunnels.stop(id).await})),
        _ => Ok(tunnels.status().await),
    }
}

#[path = "../../control-plane/src/control_plane/direct_url.rs"]
mod direct_url;

fn main() {
    let worker_threads = std::thread::available_parallelism()
        .map(|n| n.get())
        .unwrap_or(4)
        .clamp(2, 8);
    let runtime = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(worker_threads)
        .enable_all()
        .build()
        .expect("build tokio runtime");
    runtime.block_on(async_main());
}

async fn async_main() {
    let pool = Arc::new(session::ClientPool::default());
    // Pre-warm the default direct HTTP/1.1 client so TLS roots and connector
    // state are ready before the first download RPC arrives.
    let _ = pool.get(None);
    let registry = Arc::new(session::Registry::default());
    let mut running = tokio::task::JoinSet::new();
    let mut idle_mem_deadline: Option<tokio::time::Instant> = None;
    let mut idle_pool_deadline: Option<tokio::time::Instant> = None;
    let mut idle_adblock_deadline: Option<tokio::time::Instant> = None;
    let shared = Arc::new(Shared::default());
    let tunnels = Arc::new(tunnel::Tunnels::default());
    let blocker = Arc::new(adblock::Blocker::default());
    let orch = Arc::new(orchestrator::Orchestrator::default());

    // stdin blocks, so it is drained on its own thread and requests arrive here
    // as messages. That keeps the runtime free to serve transfers already in
    // flight while the engine sends the next one.
    let (line_tx, mut line_rx) = tokio::sync::mpsc::unbounded_channel::<String>();
    std::thread::spawn(move || {
        for line in io::stdin().lock().lines() {
            match line {
                Ok(line) => {
                    if line_tx.send(line).is_err() {
                        return;
                    }
                }
                Err(_) => return,
            }
        }
    });

    loop {
        let line = tokio::select! {
            line = line_rx.recv() => match line {
                Some(line) => line,
                None => break,
            },
            joined = running.join_next(), if !running.is_empty() => {
                if let Some(Err(error)) = joined {
                    eprintln!("[CORE_TASK_JOIN_FAILED] {error}");
                }
                if running.is_empty() {
                    // Reclaim freed segments promptly once all active tasks finish,
                    // then schedule follow-up idle passes for allocator settle (10s),
                    // proxy/H2 client pool pruning (60s), and adblock eviction (10m).
                    mem::collect_idle();
                    let now = tokio::time::Instant::now();
                    idle_mem_deadline = Some(now + Duration::from_secs(10));
                    idle_pool_deadline = Some(now + Duration::from_secs(61));
                    idle_adblock_deadline = Some(now + Duration::from_secs(10 * 60 + 1));
                }
                continue;
            }
            _ = async {
                if let Some(deadline) = idle_mem_deadline {
                    tokio::time::sleep_until(deadline).await;
                } else {
                    std::future::pending::<()>().await;
                }
            }, if idle_mem_deadline.is_some() && running.is_empty() => {
                idle_mem_deadline = None;
                shared.hosts.prune_stale();
                mem::collect_idle();
                continue;
            }
            _ = async {
                if let Some(deadline) = idle_pool_deadline {
                    tokio::time::sleep_until(deadline).await;
                } else {
                    std::future::pending::<()>().await;
                }
            }, if idle_pool_deadline.is_some() && running.is_empty() => {
                idle_pool_deadline = None;
                pool.prune_idle(Duration::from_secs(60));
                shared.hosts.prune_stale();
                mem::collect_idle();
                continue;
            }
            _ = async {
                if let Some(deadline) = idle_adblock_deadline {
                    tokio::time::sleep_until(deadline).await;
                } else {
                    std::future::pending::<()>().await;
                }
            }, if idle_adblock_deadline.is_some() && running.is_empty() => {
                idle_adblock_deadline = None;
                shared.hosts.prune_stale();
                if blocker.evict_if_idle(Duration::from_secs(10 * 60)) {
                    mem::collect_idle();
                }
                continue;
            }
        };
        let line = line.trim().to_string();
        if line.is_empty() {
            continue;
        }
        let request = match serde_json::from_str::<RpcRequest>(&line) {
            Ok(request) => request,
            Err(error) => {
                session::emit(&error_response(
                    serde_json::Value::Null,
                    "INVALID_JSON",
                    &error.to_string(),
                ));
                continue;
            }
        };
        match request.method.as_str() {
            "range_plan_replay" => {
                let result = serde_json::from_value::<planner::Snapshot>(request.params)
                    .map_err(|error| error.to_string())
                    .and_then(|snapshot| snapshot.replay().map_err(str::to_owned));
                session::emit(&match result {
                    Ok(widths) => serde_json::json!({"jsonrpc": "2.0", "id": request.id, "result": {"widths": widths}}),
                    Err(message) => error_response(request.id, "INVALID_PARAMS", &message),
                });
            }
            "probe" => {
                let pool = pool.clone();
                running.spawn(async move {
                    let result = async {
                        let url = request.params["url"].as_str().ok_or("missing url")?;
                        let proxy = request.params["proxy"].as_str().map(str::trim).filter(|s| !s.is_empty());
                        let client = pool.get(proxy)?;
                        match tokio::time::timeout(Duration::from_secs(12),
                            direct_url::probe_direct_url(&client, url)).await.map_err(|_| "probe timeout")? {
                            direct_url::DirectFastPathDecision::Ready(meta) => Ok(meta),
                            direct_url::DirectFastPathDecision::EscalateToPython { reason } => Err(reason),
                        }
                    }.await;
                    session::emit(&match result {
                        Ok(meta) => serde_json::json!({"jsonrpc":"2.0","id":request.id,"result":meta}),
                        Err(reason) => error_response(request.id, "PROBE_FAILED", &reason),
                    });
                });
            }
            "explore_fetch" => {
                let pool = pool.clone();
                running.spawn(async move {
                    let result = async {
                        let req = serde_json::from_value::<explore_fast::ExploreFetchRequest>(request.params)
                            .map_err(|e| e.to_string())?;
                        let proxy = req.capsule.proxy.as_deref().map(str::trim).filter(|s| !s.is_empty());
                        let client = pool.get(proxy)?;
                        explore_fast::explore_fetch(&client, req).await
                    }.await;
                    session::emit(&match result {
                        Ok(res) => serde_json::json!({"jsonrpc":"2.0","id":request.id,"result":res}),
                        Err(reason) => error_response(request.id, "EXPLORE_FETCH_FAILED", &reason),
                    });
                });
            }
            "probe_links" => {
                let pool = pool.clone();
                running.spawn(async move {
                    let result = async {
                        let req = serde_json::from_value::<explore_fast::ProbeLinksRequest>(request.params)
                            .map_err(|e| e.to_string())?;
                        let proxy = req.capsule.proxy.as_deref().map(str::trim).filter(|s| !s.is_empty());
                        let client = pool.get(proxy)?;
                        Ok::<_, String>(explore_fast::probe_links(&client, req).await)
                    }.await;
                    session::emit(&match result {
                        Ok(outcomes) => serde_json::json!({"jsonrpc":"2.0","id":request.id,"result":{"outcomes":outcomes}}),
                        Err(reason) => error_response(request.id, "PROBE_LINKS_FAILED", &reason),
                    });
                });
            }
            "egress_ip" => {
                let pool = pool.clone();
                running.spawn(async move {
                    let result = async {
                        let url = request.params["url"].as_str()
                            .map(str::trim).filter(|s| !s.is_empty())
                            .unwrap_or("https://api.ipify.org?format=json");
                        let proxy = request.params["proxy"].as_str().map(str::trim).filter(|s| !s.is_empty());
                        let client = pool.get(proxy)?;
                        let resp = tokio::time::timeout(Duration::from_secs(4), client.get(url).send())
                            .await.map_err(|_| "egress check timed out".to_string())?
                            .map_err(|e| format!("egress check failed: {e}"))?;
                        if !resp.status().is_success() {
                            return Err(format!("egress check HTTP {}", resp.status().as_u16()));
                        }
                        let ct = resp.headers().get(reqwest::header::CONTENT_TYPE)
                            .and_then(|v| v.to_str().ok()).unwrap_or("").to_ascii_lowercase();
                        let body = tokio::time::timeout(Duration::from_secs(4), resp.text())
                            .await.map_err(|_| "egress read timed out".to_string())?
                            .map_err(|e| format!("egress read failed: {e}"))?;
                        let ip = if ct.contains("json") {
                            serde_json::from_str::<serde_json::Value>(&body).ok()
                                .and_then(|v| v["ip"].as_str().map(str::to_owned))
                        } else {
                            let trimmed = body.trim();
                            (!trimmed.is_empty() && trimmed.len() <= 64).then(|| trimmed.to_owned())
                        };
                        Ok::<_, String>(serde_json::json!({ "ip": ip }))
                    }.await;
                    session::emit(&match result {
                        Ok(val) => serde_json::json!({"jsonrpc":"2.0","id":request.id,"result":val}),
                        Err(reason) => error_response(request.id, "EGRESS_CHECK_FAILED", &reason),
                    });
                });
            }
            "download" => {
                let pool = pool.clone();
                let registry = registry.clone();
                let shared = shared.clone();
                let transfer_id = request.params.get("transfer_id")
                    .and_then(serde_json::Value::as_str).map(str::to_owned);
                let control = transfer_id.as_deref().map(|id| registry.register(id));
                running.spawn(async move {
                    let response = dispatch(request, pool, control, shared).await;
                    if let Some(id) = transfer_id.as_deref() {
                        registry.forget(id);
                    }
                    session::emit_serializable(&response);
                });
            }
            "hls_download" => {
                let pool = pool.clone();
                let registry = registry.clone();
                let shared = shared.clone();
                let transfer_id = request.params.get("transfer_id")
                    .and_then(serde_json::Value::as_str).map(str::to_owned);
                let control = transfer_id.as_deref().map(|id| registry.register(id));
                running.spawn(async move {
                    let parsed = serde_json::from_value::<hls::HlsParams>(request.params);
                    let response = match parsed {
                        Ok(mut params) => {
                            params.control = control;
                            match hls::download_hls(&pool, params, shared.limiter.clone()).await {
                                Ok(res) => serde_json::json!({"jsonrpc": "2.0", "id": request.id, "result": res}),
                                Err(message) => {
                                    let code = if message == session::PAUSED_MESSAGE {
                                        "PAUSED"
                                    } else if message == session::CANCELED_MESSAGE {
                                        "CANCELED"
                                    } else if message.starts_with(hls::HLS_UNSUPPORTED_PREFIX) {
                                        "HLS_UNSUPPORTED"
                                    } else if message.starts_with("THROTTLED:") {
                                        "THROTTLED"
                                    } else if message.starts_with("RETRYABLE:") {
                                        "RETRYABLE"
                                    } else if message.starts_with("AUTH:") {
                                        "AUTH"
                                    } else {
                                        "TRANSFER_FAILED"
                                    };
                                    error_response(request.id, code, &message)
                                }
                            }
                        }
                        Err(err) => error_response(request.id, "INVALID_PARAMS", &err.to_string()),
                    };
                    if let Some(id) = transfer_id.as_deref() {
                        registry.forget(id);
                        shared.transfer_limiters.remove(id);
                    }
                    session::emit_serializable(&response);
                });
            }
            "set_bandwidth" => {
                let rate = request.params.get("bytes_per_second").and_then(serde_json::Value::as_u64);
                session::emit(&match rate {
                    Some(rate) => {
                        shared.limiter.set_rate(rate);
                        serde_json::json!({"jsonrpc": "2.0", "id": request.id, "result": {"bytes_per_second": rate}})
                    }
                    None => error_response(request.id, "INVALID_PARAMS", "bytes_per_second must be a whole number"),
                });
            }
            "set_transfer_bandwidth" => {
                let transfer_id = request.params.get("transfer_id").and_then(serde_json::Value::as_str);
                let rate = request.params.get("bytes_per_second").and_then(serde_json::Value::as_u64);
                session::emit(&match (transfer_id, rate) {
                    (Some(id), Some(rate)) if !id.is_empty() => {
                        shared.transfer_limiters.set_transfer_rate(id, rate);
                        serde_json::json!({"jsonrpc": "2.0", "id": request.id, "result": {"transfer_id": id, "bytes_per_second": rate}})
                    }
                    _ => error_response(
                        request.id,
                        "INVALID_PARAMS",
                        "transfer_id (non-empty string) and bytes_per_second (whole number) are required",
                    ),
                });
            }
            // Stopping is answered immediately; the transfer itself unwinds at
            // its next chunk boundary and reports its own outcome.
            "pause" | "cancel" => {
                let cancel = request.method == "cancel";
                let transfer_id = request
                    .params
                    .get("transfer_id")
                    .and_then(serde_json::Value::as_str)
                    .unwrap_or_default()
                    .to_string();
                let stopping = registry.stop(&transfer_id, cancel);
                session::emit(&serde_json::json!({
                    "jsonrpc": "2.0",
                    "id": request.id,
                    "result": {"transfer_id": transfer_id, "stopping": stopping},
                }));
            }
            // Loading lists takes a moment and checks can be large batches:
            // both run off the request loop.
            "adblock_load" | "adblock_check" | "adblock_cosmetic" => {
                let blocker = blocker.clone();
                running.spawn(async move {
                    let result = tokio::task::spawn_blocking(move || blocker.request(&request.method, &request.params).map(|r| (request.id.clone(), r)).map_err(|e| (request.id, e)))
                        .await
                        .unwrap_or_else(|join| Err((serde_json::Value::Null, join.to_string())));
                    session::emit(&match result {
                        Ok((id, result)) => serde_json::json!({"jsonrpc": "2.0", "id": id, "result": result}),
                        Err((id, message)) => error_response(id, "ADBLOCK_FAILED", &message),
                    });
                });
            }
            // Tunnels start on their own task: the first handshake can take
            // seconds and must not hold up transfers or other requests.
            "tunnel_start" | "tunnel_stop" | "tunnel_status" => {
                let tunnels = tunnels.clone();
                running.spawn(async move {
                    let result = tunnel_request(&tunnels, &request.method, &request.params).await;
                    session::emit(&match result {
                        Ok(result) => serde_json::json!({"jsonrpc": "2.0", "id": request.id, "result": result}),
                        Err(message) => error_response(request.id, "TUNNEL_FAILED", &message),
                    });
                });
            }
            "orchestrator_configure"
            | "orchestrator_sync_task"
            | "orchestrator_remove_task"
            | "orchestrator_reconcile"
            | "orchestrator_acquire_ctrl"
            | "orchestrator_report_outcome"
            | "orchestrator_reset_host"
            | "orchestrator_host_signal"
            | "orchestrator_host_status"
            | "orchestrator_host_width_sample"
            | "orchestrator_item_width_tick"
            | "orchestrator_hydrate_item_ceiling"
            | "orchestrator_host_pace"
            | "orchestrator_package_gate"
            | "orchestrator_snapshot" => {
                let result = orch.request(&request.method, &request.params);
                session::emit(&match result {
                    Ok(value) => serde_json::json!({"jsonrpc": "2.0", "id": request.id, "result": value}),
                    Err(message) => error_response(request.id, "ORCHESTRATOR_FAILED", &message),
                });
            }
            "explore_rank" => {
                let result = explore_ranker::handle_request(&request.params);
                session::emit(&match result {
                    Ok(value) => serde_json::json!({"jsonrpc": "2.0", "id": request.id, "result": value}),
                    Err(message) => error_response(request.id, "EXPLORE_RANK_FAILED", &message),
                });
            }
            "explore_gbdt_score" => {
                let result = explore_gbdt::handle_request(&request.params);
                session::emit(&match result {
                    Ok(value) => serde_json::json!({"jsonrpc": "2.0", "id": request.id, "result": value}),
                    Err(message) => error_response(request.id, "EXPLORE_GBDT_FAILED", &message),
                });
            }
            "explore_pick" => {
                let result = explore_pick::handle_request(&request.params);
                session::emit(&match result {
                    Ok(value) => serde_json::json!({"jsonrpc": "2.0", "id": request.id, "result": value}),
                    Err(message) => error_response(request.id, "EXPLORE_PICK_FAILED", &message),
                });
            }
            "explore_likely" => {
                let result = explore_pick::likely::handle_request(&request.params);
                session::emit(&match result {
                    Ok(value) => serde_json::json!({"jsonrpc": "2.0", "id": request.id, "result": value}),
                    Err(message) => error_response(request.id, "EXPLORE_LIKELY_FAILED", &message),
                });
            }
            "dom_clean" => {
                let result = dom_tools::handle_dom_clean(&request.params);
                session::emit(&match result {
                    Ok(value) => serde_json::json!({"jsonrpc": "2.0", "id": request.id, "result": value}),
                    Err(message) => error_response(request.id, "DOM_CLEAN_FAILED", &message),
                });
            }
            "dom_extract_menus" => {
                let result = dom_menus::handle_dom_extract_menus(&request.params);
                session::emit(&match result {
                    Ok(value) => serde_json::json!({"jsonrpc": "2.0", "id": request.id, "result": value}),
                    Err(message) => error_response(request.id, "DOM_EXTRACT_MENUS_FAILED", &message),
                });
            }
            "dom_score" => {
                let result = dom_tools::handle_dom_score(&request.params);
                session::emit(&match result {
                    Ok(value) => serde_json::json!({"jsonrpc": "2.0", "id": request.id, "result": value}),
                    Err(message) => error_response(request.id, "DOM_SCORE_FAILED", &message),
                });
            }
            "explore_rank_page" => {
                let result = contextual::handle_explore_rank_page(&request.params);
                session::emit(&match result {
                    Ok(value) => serde_json::json!({"jsonrpc": "2.0", "id": request.id, "result": value}),
                    Err(message) => error_response(request.id, "EXPLORE_RANK_PAGE_FAILED", &message),
                });
            }
            "remote_zip_list" => {
                let url = request.params.get("url").and_then(|v| v.as_str()).unwrap_or("").to_string();
                let proxy = request.params.get("proxy").and_then(|v| v.as_str()).map(str::to_string);
                let hdrs_map: HashMap<String, String> = request
                    .params
                    .get("headers")
                    .and_then(|v| serde_json::from_value(v.clone()).ok())
                    .unwrap_or_default();
                let id = request.id;
                let pool = pool.clone();
                running.spawn(async move {
                    let res = async {
                        let client = pool.get(proxy.as_deref())?;
                        let hdrs = headers(&hdrs_map)?;
                        remote_zip::list_remote_zip(&client, &url, &hdrs).await
                    }
                    .await;
                    session::emit(&match res {
                        Ok(listing) => serde_json::json!({"jsonrpc": "2.0", "id": id, "result": listing}),
                        Err(message) => error_response(id, "REMOTE_ZIP_FAILED", &message),
                    });
                });
            }
            "prepare_repair" => {
                let final_path = request.params.get("final_path").and_then(|v| v.as_str()).unwrap_or("");
                let part_path = request.params.get("part_path").and_then(|v| v.as_str()).unwrap_or("");
                let journal_path = request.params.get("journal_path").and_then(|v| v.as_str()).unwrap_or("");
                let identity = request.params.get("identity").and_then(|v| v.as_str()).unwrap_or("").to_string();
                let spans: Vec<(u64, u64)> = request
                    .params
                    .get("damaged_spans")
                    .and_then(|v| serde_json::from_value(v.clone()).ok())
                    .unwrap_or_default();
                let result = repair::prepare_file_for_repair(
                    Path::new(final_path),
                    Path::new(part_path),
                    Path::new(journal_path),
                    identity,
                    &spans,
                );
                session::emit(&match result {
                    Ok(missing_spans) => serde_json::json!({"jsonrpc": "2.0", "id": request.id, "result": {"missing_spans": missing_spans}}),
                    Err(message) => error_response(request.id, "REPAIR_FAILED", &message),
                });
            }
            "verify_mirror" => {
                let mirror_url = request.params.get("mirror_url").and_then(|v| v.as_str()).unwrap_or("").to_string();
                let part_path = PathBuf::from(request.params.get("part_path").and_then(|v| v.as_str()).unwrap_or(""));
                let expected_size = request.params.get("expected_size").and_then(|v| v.as_u64()).unwrap_or(0);
                let proxy = request.params.get("proxy").and_then(|v| v.as_str()).map(str::to_string);
                let hdrs_map: HashMap<String, String> = request
                    .params
                    .get("headers")
                    .and_then(|v| serde_json::from_value(v.clone()).ok())
                    .unwrap_or_default();
                let id = request.id;
                let pool = pool.clone();
                running.spawn(async move {
                    let res = async {
                        let client = pool.get(proxy.as_deref())?;
                        let hdrs = headers(&hdrs_map)?;
                        mirrors::verify_mirror(&client, &mirror_url, &hdrs, &part_path, expected_size).await
                    }
                    .await;
                    session::emit(&match res {
                        Ok(valid) => serde_json::json!({"jsonrpc": "2.0", "id": id, "result": {"valid": valid}}),
                        Err(message) => error_response(id, "VERIFY_MIRROR_FAILED", &message),
                    });
                });
            }
            other => {
                let message = other.to_string();
                session::emit(&error_response(request.id, "METHOD_NOT_FOUND", &message));
            }
        }
    }

    // stdin closed: when managed by a parent controller (Python engine or Rust
    // control plane), pause in-flight transfers immediately so an orphaned helper
    // never races with a restarted engine over `.part` files. Standalone piped
    // CLI invocations without MOSSDL_EXIT_ON_STDIN_EOF=1 still let in-flight jobs finish.
    let exit_on_eof = std::env::var("MOSSDL_EXIT_ON_STDIN_EOF")
        .map(|v| v == "1" || v.eq_ignore_ascii_case("true"))
        .unwrap_or(false);
    if exit_on_eof {
        let paused = registry.pause_all();
        if paused > 0 {
            eprintln!("[CORE_STDIN_EOF] pausing {paused} in-flight transfer(s) on parent disconnect");
        }
    }
    while let Some(result) = running.join_next().await {
        if let Err(error) = result {
            eprintln!("[CORE_TASK_JOIN_FAILED] {error}");
        }
    }
}

#[cfg(test)]
mod skip_probe_tests {
    use super::*;

    #[test]
    fn evaluate_skip_probe_accepts_verified_metadata() {
        assert_eq!(
            evaluate_skip_probe(Some(1024 * 1024), Some(true), false),
            SkipProbeDecision::Use { size: 1024 * 1024 }
        );
    }

    #[test]
    fn evaluate_skip_probe_disqualifies_each_missing_condition() {
        assert_eq!(
            evaluate_skip_probe(None, Some(true), false),
            SkipProbeDecision::Disqualified {
                reason: "missing_known_size"
            }
        );
        assert_eq!(
            evaluate_skip_probe(Some(0), Some(true), false),
            SkipProbeDecision::Disqualified {
                reason: "known_size_zero"
            }
        );
        assert_eq!(
            evaluate_skip_probe(Some(4096), None, false),
            SkipProbeDecision::Disqualified {
                reason: "missing_accept_ranges"
            }
        );
        assert_eq!(
            evaluate_skip_probe(Some(4096), Some(false), false),
            SkipProbeDecision::Disqualified {
                reason: "accept_ranges_false"
            }
        );
        assert_eq!(
            evaluate_skip_probe(Some(4096), Some(true), true),
            SkipProbeDecision::Disqualified {
                reason: "existing_partial_state"
            }
        );
    }

    #[test]
    fn download_params_deserializes_with_and_without_skip_probe_fields() {
        let minimal = serde_json::json!({
            "url": "http://127.0.0.1:8080/file.bin",
            "root": "/tmp",
            "relative_path": "file.bin"
        });
        let parsed: DownloadParams = serde_json::from_value(minimal).expect("minimal params");
        assert_eq!(parsed.known_size, None);
        assert_eq!(parsed.known_accept_ranges, None);
        assert!(!parsed.skip_probe_active);

        let with_known = serde_json::json!({
            "url": "http://127.0.0.1:8080/file.bin",
            "root": "/tmp",
            "relative_path": "file.bin",
            "known_size": 1048576,
            "known_accept_ranges": true
        });
        let parsed: DownloadParams = serde_json::from_value(with_known).expect("known params");
        assert_eq!(parsed.known_size, Some(1048576));
        assert_eq!(parsed.known_accept_ranges, Some(true));
        assert!(!parsed.skip_probe_active);
    }
}

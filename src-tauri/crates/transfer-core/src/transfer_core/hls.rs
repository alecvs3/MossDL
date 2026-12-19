//! Native concurrent HLS (VOD) segment downloader for `transfer-core`.
//!
//! Fetches `#EXTM3U` master/media playlists and downloads segments concurrently
//! through the shared `ClientPool` (honoring proxy/WireGuard routes), shared
//! `RateLimiter`, and `TransferControl` pause/cancel switch. Any unsupported
//! playlist feature (live stream without `#EXT-X-ENDLIST`, LL-HLS parts,
//! `SAMPLE-AES` / non-identity DRM) fails fast with `HLS_UNSUPPORTED:<reason>`
//! before creating output files so the engine can fall back to FFmpeg cleanly.

use crate::checkpoint;
use crate::limiter::RateLimiter;
use crate::retry::{parse_retry_after, Backoff};
use crate::session::{self, ClientPool, TransferControl};
use crate::storage;
use crate::{emit_progress, headers as build_headers, safe_destination, transport_signal_code};
use aes::Aes128;
use cbc::cipher::{block_padding::Pkcs7, BlockDecryptMut, KeyIvInit};
use flate2::read::{DeflateDecoder, GzDecoder};
use reqwest::header::{HeaderMap, CONTENT_ENCODING, RANGE};
use reqwest::Client;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::{BTreeMap, HashMap};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use tokio::fs::{self, OpenOptions};
use tokio::io::AsyncWriteExt;
use tokio::sync::{Mutex, Semaphore};
use tokio::task::JoinSet;
use url::Url;

type Aes128CbcDec = cbc::Decryptor<Aes128>;

pub const HLS_UNSUPPORTED_PREFIX: &str = "HLS_UNSUPPORTED:";
const DEFAULT_MAX_SEGMENTS: usize = 6;
const MAX_ALLOWED_SEGMENTS: usize = 16;
const CHECKPOINT_INTERVAL: usize = 8;

#[derive(Debug, Deserialize)]
pub struct HlsParams {
    pub url: String,
    pub root: String,
    pub relative_path: String,
    #[serde(default)]
    pub headers: HashMap<String, String>,
    pub proxy: Option<String>,
    pub max_segments: Option<usize>,
    #[serde(default = "default_retries")]
    pub max_retries: usize,
    pub bandwidth_bytes_per_second: Option<u64>,
    pub preferred_bandwidth: Option<u64>,
    pub transfer_id: Option<String>,
    pub mark_of_the_web: Option<bool>,
    pub referrer_url: Option<String>,
    #[serde(skip)]
    pub control: Option<Arc<TransferControl>>,
}

fn default_retries() -> usize {
    4
}

impl HlsParams {
    fn check_control(&self) -> Result<(), String> {
        if let Some(control) = &self.control {
            control.check()?;
        }
        Ok(())
    }
}

#[derive(Debug, Serialize)]
pub struct HlsResult {
    pub path: String,
    pub bytes: u64,
    pub segments: usize,
    pub container_hint: &'static str,
    pub sha256: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct ByteRange {
    offset: u64,
    length: u64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct AesKey {
    uri: String,
    iv: [u8; 16],
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct Segment {
    index: usize,
    url: String,
    byte_range: Option<ByteRange>,
    key: Option<AesKey>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct MediaPlaylist {
    init: Option<Segment>,
    segments: Vec<Segment>,
    container_hint: &'static str,
    fingerprint: String,
}

#[derive(Debug, Serialize, Deserialize)]
struct HlsResumeState {
    fingerprint: String,
    next_index: usize,
    bytes_written: u64,
    init_written: bool,
}

fn unsupported(reason: impl std::fmt::Display) -> String {
    format!("{HLS_UNSUPPORTED_PREFIX}{reason}")
}

fn parse_attrs(raw: &str) -> HashMap<String, String> {
    let mut map = HashMap::new();
    let mut rest = raw.trim();
    while !rest.is_empty() {
        let Some(eq) = rest.find('=') else { break };
        let key = rest[..eq].trim().to_ascii_uppercase();
        rest = rest[eq + 1..].trim_start();
        let value = if let Some(stripped) = rest.strip_prefix('"') {
            let Some(end_q) = stripped.find('"') else {
                map.insert(key, stripped.to_string());
                break;
            };
            let v = stripped[..end_q].to_string();
            rest = stripped[end_q + 1..].trim_start_matches([',', ' ', '\t']);
            v
        } else {
            let end = rest.find(',').unwrap_or(rest.len());
            let v = rest[..end].trim().to_string();
            rest = if end < rest.len() { rest[end + 1..].trim_start() } else { "" };
            v
        };
        map.insert(key, value);
    }
    map
}

fn parse_byterange(spec: &str, prev_end: u64) -> Result<ByteRange, String> {
    let spec = spec.trim().trim_matches('"');
    let (len_str, off_str) = match spec.split_once('@') {
        Some((l, o)) => (l, Some(o)),
        None => (spec, None),
    };
    let length = len_str
        .trim()
        .parse::<u64>()
        .map_err(|_| unsupported(format!("invalid BYTERANGE length '{spec}'")))?;
    let offset = match off_str {
        Some(o) => o
            .trim()
            .parse::<u64>()
            .map_err(|_| unsupported(format!("invalid BYTERANGE offset '{spec}'")))?,
        None => prev_end,
    };
    Ok(ByteRange { offset, length })
}

fn parse_iv(raw: &str) -> Result<[u8; 16], String> {
    let hex = raw
        .trim()
        .strip_prefix("0x")
        .or_else(|| raw.trim().strip_prefix("0X"))
        .unwrap_or(raw.trim());
    if hex.len() > 32 {
        return Err(unsupported("AES-128 IV exceeds 16 bytes"));
    }
    let padded = format!("{hex:0>32}");
    let mut out = [0u8; 16];
    for (i, slot) in out.iter_mut().enumerate() {
        *slot = u8::from_str_radix(&padded[i * 2..i * 2 + 2], 16)
            .map_err(|_| unsupported(format!("invalid AES-128 IV '{raw}'")))?;
    }
    Ok(out)
}

fn resolve_url(base: &Url, rel: &str) -> Result<String, String> {
    base.join(rel.trim())
        .map(|u| u.to_string())
        .map_err(|e| format!("invalid HLS URL '{rel}': {e}"))
}

fn is_master_playlist(text: &str) -> bool {
    text.lines().any(|l| l.trim_start().starts_with("#EXT-X-STREAM-INF:"))
}

fn select_master_variant(text: &str, base: &Url, preferred_bw: Option<u64>) -> Result<String, String> {
    let mut variants: Vec<(u64, String)> = Vec::new();
    let mut pending_bw: Option<u64> = None;
    for raw in text.lines() {
        let line = raw.trim();
        if line.is_empty() {
            continue;
        }
        if let Some(rest) = line.strip_prefix("#EXT-X-STREAM-INF:") {
            let attrs = parse_attrs(rest);
            pending_bw = attrs
                .get("BANDWIDTH")
                .and_then(|v| v.parse::<u64>().ok())
                .or(Some(0));
            continue;
        }
        if line.starts_with('#') {
            continue;
        }
        if let Some(bw) = pending_bw.take() {
            variants.push((bw, resolve_url(base, line)?));
        }
    }
    if variants.is_empty() {
        return Err(unsupported("master playlist has no selectable variants"));
    }
    let chosen = if let Some(target) = preferred_bw {
        variants
            .iter()
            .filter(|(bw, _)| *bw <= target)
            .max_by_key(|(bw, _)| *bw)
            .or_else(|| variants.iter().min_by_key(|(bw, _)| *bw))
    } else {
        variants.iter().max_by_key(|(bw, _)| *bw)
    };
    Ok(chosen.expect("non-empty").1.clone())
}

fn parse_media_playlist(text: &str, base: &Url) -> Result<MediaPlaylist, String> {
    let mut lines = text.lines().map(str::trim);
    let first = lines.find(|l| !l.is_empty()).unwrap_or_default();
    if !first.starts_with("#EXTM3U") {
        return Err(unsupported("playlist missing #EXTM3U header"));
    }

    let mut has_endlist = false;
    let mut media_seq: u64 = 0;
    let mut current_key_uri: Option<String> = None;
    let mut current_key_iv: Option<[u8; 16]> = None;
    let mut pending_byterange: Option<ByteRange> = None;
    let mut last_byterange_end: u64 = 0;
    let mut last_byterange_url: Option<String> = None;
    let mut init: Option<Segment> = None;
    let mut segments: Vec<Segment> = Vec::new();
    let mut hasher = Sha256::new();

    for raw in text.lines() {
        let line = raw.trim();
        if line.is_empty() {
            continue;
        }
        if line == "#EXT-X-ENDLIST" {
            has_endlist = true;
            continue;
        }
        if line.starts_with("#EXT-X-PART:") || line.starts_with("#EXT-X-PRELOAD-HINT:") {
            return Err(unsupported("low-latency HLS (EXT-X-PART)"));
        }
        if let Some(rest) = line.strip_prefix("#EXT-X-MEDIA-SEQUENCE:") {
            media_seq = rest.trim().parse::<u64>().unwrap_or(0);
            continue;
        }
        if let Some(rest) = line.strip_prefix("#EXT-X-KEY:") {
            let attrs = parse_attrs(rest);
            let method = attrs
                .get("METHOD")
                .map(|m| m.to_ascii_uppercase())
                .unwrap_or_else(|| "NONE".into());
            let keyformat = attrs
                .get("KEYFORMAT")
                .map(|v| v.to_ascii_lowercase())
                .unwrap_or_default();
            if method == "NONE" {
                current_key_uri = None;
                current_key_iv = None;
            } else if method == "AES-128" {
                if !keyformat.is_empty() && keyformat != "identity" {
                    return Err(unsupported(format!("DRM KEYFORMAT={keyformat}")));
                }
                let uri = attrs
                    .get("URI")
                    .ok_or_else(|| unsupported("AES-128 key missing URI"))?;
                current_key_uri = Some(resolve_url(base, uri)?);
                current_key_iv = match attrs.get("IV") {
                    Some(iv) => Some(parse_iv(iv)?),
                    None => None,
                };
            } else {
                return Err(unsupported(format!("encryption METHOD={method}")));
            }
            continue;
        }
        if let Some(rest) = line.strip_prefix("#EXT-X-MAP:") {
            let attrs = parse_attrs(rest);
            let uri = attrs
                .get("URI")
                .ok_or_else(|| unsupported("EXT-X-MAP missing URI"))?;
            let resolved = resolve_url(base, uri)?;
            let byte_range = match attrs.get("BYTERANGE") {
                Some(spec) => Some(parse_byterange(spec, 0)?),
                None => None,
            };
            let key = current_key_uri.as_ref().map(|k_uri| AesKey {
                uri: k_uri.clone(),
                iv: current_key_iv.unwrap_or_else(|| seq_iv(media_seq)),
            });
            hasher.update(b"MAP:");
            hasher.update(resolved.as_bytes());
            init = Some(Segment {
                index: 0,
                url: resolved,
                byte_range,
                key,
            });
            continue;
        }
        if let Some(rest) = line.strip_prefix("#EXT-X-BYTERANGE:") {
            pending_byterange = Some(parse_byterange(rest, last_byterange_end)?);
            continue;
        }
        if line.starts_with('#') {
            continue;
        }

        let resolved = resolve_url(base, line)?;
        let byte_range = if let Some(mut br) = pending_byterange.take() {
            if last_byterange_url.as_deref() != Some(resolved.as_str()) && br.offset == last_byterange_end && br.offset > 0 {
                // Spec says implicit offset applies only to consecutive sub-ranges of the same URI.
                if last_byterange_url.is_some() {
                    br.offset = 0;
                }
            }
            last_byterange_end = br.offset + br.length;
            last_byterange_url = Some(resolved.clone());
            Some(br)
        } else {
            last_byterange_url = None;
            last_byterange_end = 0;
            None
        };
        let index = segments.len();
        let seq = media_seq + index as u64;
        let key = current_key_uri.as_ref().map(|k_uri| AesKey {
            uri: k_uri.clone(),
            iv: current_key_iv.unwrap_or_else(|| seq_iv(seq)),
        });
        hasher.update(resolved.as_bytes());
        if let Some(br) = &byte_range {
            hasher.update(format!("@{}:{}", br.offset, br.length).as_bytes());
        }
        hasher.update(b"\n");
        segments.push(Segment {
            index,
            url: resolved,
            byte_range,
            key,
        });
    }

    if !has_endlist {
        return Err(unsupported("live stream without #EXT-X-ENDLIST"));
    }
    if segments.is_empty() {
        return Err(unsupported("playlist contains no media segments"));
    }
    let container_hint = if init.is_some() { "fmp4" } else { "ts" };
    Ok(MediaPlaylist {
        init,
        segments,
        container_hint,
        fingerprint: format!("{:x}", hasher.finalize()),
    })
}

fn seq_iv(seq: u64) -> [u8; 16] {
    let mut iv = [0u8; 16];
    iv[8..16].copy_from_slice(&seq.to_be_bytes());
    iv
}

fn decode_body(raw: Vec<u8>, encoding: &str) -> Result<Vec<u8>, String> {
    match encoding.trim().to_ascii_lowercase().as_str() {
        "gzip" | "x-gzip" => {
            let mut out = Vec::new();
            GzDecoder::new(raw.as_slice())
                .read_to_end(&mut out)
                .map_err(|e| format!("gzip decode failed: {e}"))?;
            Ok(out)
        }
        "deflate" => {
            let mut out = Vec::new();
            DeflateDecoder::new(raw.as_slice())
                .read_to_end(&mut out)
                .map_err(|e| format!("deflate decode failed: {e}"))?;
            Ok(out)
        }
        _ => Ok(raw),
    }
}

fn decrypt_aes128(mut data: Vec<u8>, key: &[u8; 16], iv: &[u8; 16]) -> Result<Vec<u8>, String> {
    if data.is_empty() || data.len() % 16 != 0 {
        return Err(format!("AES-128 segment length {} is not block-aligned", data.len()));
    }
    let dec = Aes128CbcDec::new(key.into(), iv.into());
    let plain = dec
        .decrypt_padded_mut::<Pkcs7>(&mut data)
        .map_err(|_| "AES-128 PKCS7 unpadding failed".to_string())?;
    Ok(plain.to_vec())
}

async fn sleep_interruptible(delay_secs: f64, control: Option<&TransferControl>) -> Result<(), String> {
    let dur = std::time::Duration::from_secs_f64(delay_secs.clamp(0.0, 60.0));
    if dur.is_zero() {
        return Ok(());
    }
    if let Some(c) = control {
        tokio::select! {
            _ = tokio::time::sleep(dur) => Ok(()),
            reason = c.stopped() => Err(reason),
        }
    } else {
        tokio::time::sleep(dur).await;
        Ok(())
    }
}

async fn fetch_bytes(
    client: &Client,
    url: &str,
    headers: &HeaderMap,
    byte_range: Option<&ByteRange>,
    max_retries: usize,
    limiter: &RateLimiter,
    control: Option<&TransferControl>,
) -> Result<Vec<u8>, String> {
    let mut backoff = Backoff::default();
    for attempt in 0..=max_retries {
        if let Some(c) = control {
            c.check()?;
        }
        let mut req = client.get(url).headers(headers.clone());
        if let Some(br) = byte_range {
            let end = br.offset + br.length.saturating_sub(1);
            req = req.header(RANGE, format!("bytes={}-{end}", br.offset));
        }
        match req.send().await {
            Ok(resp) => {
                let status = resp.status();
                if status.is_success() {
                    let enc = resp
                        .headers()
                        .get(CONTENT_ENCODING)
                        .and_then(|v| v.to_str().ok())
                        .unwrap_or("")
                        .to_string();
                    let raw = match resp.bytes().await {
                        Ok(b) => b,
                        Err(e) if attempt < max_retries => {
                            let delay = backoff.after_drop();
                            eprintln!("[HLS_RETRY] body read failed ({e}); attempt {}/{}", attempt + 1, max_retries);
                            sleep_interruptible(delay, control).await?;
                            continue;
                        }
                        Err(e) => return Err(format!("HLS body read failed: {e}")),
                    };
                    limiter.acquire(raw.len()).await;
                    return decode_body(raw.to_vec(), &enc);
                }
                let code = transport_signal_code(status, resp.headers());
                let retry_after = parse_retry_after(resp.headers());
                let retryable = code.starts_with("RETRYABLE:") || code.starts_with("THROTTLED:");
                if retryable && attempt < max_retries {
                    let delay = retry_after.unwrap_or_else(|| backoff.next(1.0, 60.0));
                    eprintln!("[HLS_RETRY] {code} for {url}; attempt {}/{}", attempt + 1, max_retries);
                    sleep_interruptible(delay, control).await?;
                    continue;
                }
                return Err(format!("{code} {url}"));
            }
            Err(e) if attempt < max_retries => {
                let delay = backoff.after_drop();
                eprintln!("[HLS_RETRY] request failed ({e}); attempt {}/{}", attempt + 1, max_retries);
                sleep_interruptible(delay, control).await?;
            }
            Err(e) => return Err(format!("HLS request failed for {url}: {e}")),
        }
    }
    Err(format!("HLS request exhausted retries for {url}"))
}

async fn load_key(
    cache: &Mutex<HashMap<String, [u8; 16]>>,
    client: &Client,
    uri: &str,
    headers: &HeaderMap,
    max_retries: usize,
    limiter: &RateLimiter,
    control: Option<&TransferControl>,
) -> Result<[u8; 16], String> {
    if let Some(k) = cache.lock().await.get(uri).copied() {
        return Ok(k);
    }
    let bytes = fetch_bytes(client, uri, headers, None, max_retries, limiter, control).await?;
    if bytes.len() != 16 {
        return Err(unsupported(format!("AES-128 key must be 16 bytes, got {}", bytes.len())));
    }
    let mut key = [0u8; 16];
    key.copy_from_slice(&bytes);
    cache.lock().await.insert(uri.to_string(), key);
    Ok(key)
}

async fn fetch_segment(
    client: &Client,
    seg: Segment,
    headers: &HeaderMap,
    key_cache: &Mutex<HashMap<String, [u8; 16]>>,
    max_retries: usize,
    limiter: &RateLimiter,
    control: Option<&TransferControl>,
) -> Result<Vec<u8>, String> {
    let data = fetch_bytes(
        client,
        &seg.url,
        headers,
        seg.byte_range.as_ref(),
        max_retries,
        limiter,
        control,
    )
    .await?;
    if let Some(aes_key) = seg.key {
        let key = load_key(key_cache, client, &aes_key.uri, headers, max_retries, limiter, control).await?;
        decrypt_aes128(data, &key, &aes_key.iv)
    } else {
        Ok(data)
    }
}

fn part_and_state_paths(destination: &Path) -> (PathBuf, PathBuf) {
    let name = destination
        .file_name()
        .and_then(|v| v.to_str())
        .unwrap_or("hls_download");
    (
        destination.with_file_name(format!("{name}.part")),
        destination.with_file_name(format!("{name}.hls.json")),
    )
}

async fn write_resume_state(path: &Path, state: &HlsResumeState) -> Result<(), String> {
    let tmp = path.with_extension("json.tmp");
    let json = serde_json::to_vec(state).map_err(|e| e.to_string())?;
    fs::write(&tmp, &json).await.map_err(|e| e.to_string())?;
    checkpoint::replace(&tmp, path)
}

async fn hash_file_sha256(path: &Path) -> Result<String, String> {
    let path = path.to_path_buf();
    tokio::task::spawn_blocking(move || {
        let mut file = std::fs::File::open(&path).map_err(|e| e.to_string())?;
        let mut hasher = Sha256::new();
        let mut buf = vec![0u8; 256 * 1024];
        loop {
            let n = std::io::Read::read(&mut file, &mut buf).map_err(|e| e.to_string())?;
            if n == 0 {
                break;
            }
            hasher.update(&buf[..n]);
        }
        Ok(format!("{:x}", hasher.finalize()))
    })
    .await
    .map_err(|e| e.to_string())?
}

pub async fn download_hls(
    pool: &ClientPool,
    params: HlsParams,
    limiter: Arc<RateLimiter>,
) -> Result<HlsResult, String> {
    params.check_control()?;
    if let Some(rate) = params.bandwidth_bytes_per_second {
        limiter.set_rate(rate);
    }
    let destination = safe_destination(&params.root, &params.relative_path)?;
    let req_headers = build_headers(&params.headers)?;
    let client = pool.get(params.proxy.as_deref())?;
    let control = params.control.as_deref();

    // 1. Fetch and parse playlist (resolve master -> media up to 1 hop).
    let mut playlist_url = Url::parse(&params.url)
        .map_err(|e| format!("invalid HLS playlist URL: {e}"))?;
    let mut raw_playlist = fetch_bytes(
        &client,
        playlist_url.as_str(),
        &req_headers,
        None,
        params.max_retries,
        &limiter,
        control,
    )
    .await?;
    let mut text = String::from_utf8(raw_playlist)
        .map_err(|_| unsupported("playlist is not valid UTF-8"))?;
    if is_master_playlist(&text) {
        let variant_url = select_master_variant(&text, &playlist_url, params.preferred_bandwidth)?;
        playlist_url = Url::parse(&variant_url).map_err(|e| format!("invalid variant URL: {e}"))?;
        raw_playlist = fetch_bytes(
            &client,
            playlist_url.as_str(),
            &req_headers,
            None,
            params.max_retries,
            &limiter,
            control,
        )
        .await?;
        text = String::from_utf8(raw_playlist)
            .map_err(|_| unsupported("variant playlist is not valid UTF-8"))?;
    }
    let playlist = parse_media_playlist(&text, &playlist_url)?;
    let total_segments = playlist.segments.len();

    // 2. Prepare destination and optional resume state.
    if let Some(parent) = destination.parent() {
        fs::create_dir_all(parent).await.map_err(|e| e.to_string())?;
    }
    let (part_path, state_path) = part_and_state_paths(&destination);
    let mut resume = match fs::read(&state_path).await {
        Ok(bytes) => serde_json::from_slice::<HlsResumeState>(&bytes).ok(),
        Err(_) => None,
    }
    .filter(|s| s.fingerprint == playlist.fingerprint && s.next_index <= total_segments);

    let part_len = fs::metadata(&part_path).await.map(|m| m.len()).unwrap_or(0);
    if let Some(ref s) = resume {
        if part_len < s.bytes_written {
            resume = None;
        }
    }
    let mut state = resume.unwrap_or(HlsResumeState {
        fingerprint: playlist.fingerprint.clone(),
        next_index: 0,
        bytes_written: 0,
        init_written: false,
    });

    let mut file = if state.bytes_written > 0 {
        let f = OpenOptions::new()
            .create(true)
            .write(true)
            .open(&part_path)
            .await
            .map_err(|e| e.to_string())?;
        f.set_len(state.bytes_written).await.map_err(|e| e.to_string())?;
        OpenOptions::new()
            .append(true)
            .open(&part_path)
            .await
            .map_err(|e| e.to_string())?
    } else {
        OpenOptions::new()
            .create(true)
            .truncate(true)
            .write(true)
            .open(&part_path)
            .await
            .map_err(|e| e.to_string())?
    };

    let key_cache = Arc::new(Mutex::new(HashMap::new()));

    // 3. Write fMP4 init segment if needed.
    if let Some(init_seg) = playlist.init.clone() {
        if !state.init_written {
            let bytes = fetch_segment(
                &client,
                init_seg,
                &req_headers,
                &key_cache,
                params.max_retries,
                &limiter,
                control,
            )
            .await?;
            file.write_all(&bytes).await.map_err(|e| e.to_string())?;
            state.bytes_written += bytes.len() as u64;
            state.init_written = true;
            file.flush().await.map_err(|e| e.to_string())?;
            file.sync_data().await.map_err(|e| e.to_string())?;
            write_resume_state(&state_path, &state).await?;
        }
    }

    // 4. Sliding-window concurrent segment download with ordered disk flush.
    let concurrency = params
        .max_segments
        .unwrap_or(DEFAULT_MAX_SEGMENTS)
        .clamp(1, MAX_ALLOWED_SEGMENTS)
        .min(total_segments);
    let max_in_flight = concurrency * 3;
    let sem = Arc::new(Semaphore::new(concurrency));
    let mut join_set: JoinSet<Result<(usize, Vec<u8>), String>> = JoinSet::new();
    let mut reorder: BTreeMap<usize, Vec<u8>> = BTreeMap::new();
    let mut spawn_cursor = state.next_index;
    let mut flushed_since_ckpt = 0usize;

    let result: Result<(), String> = async {
        while state.next_index < total_segments {
            params.check_control()?;
            while spawn_cursor < total_segments
                && (spawn_cursor - state.next_index) < max_in_flight
                && join_set.len() < max_in_flight
            {
                let seg = playlist.segments[spawn_cursor].clone();
                let idx = seg.index;
                spawn_cursor += 1;
                let sem_c = sem.clone();
                let client_c = client.clone();
                let headers_c = req_headers.clone();
                let cache_c = key_cache.clone();
                let limiter_c = limiter.clone();
                let control_c = params.control.clone();
                let retries = params.max_retries;
                join_set.spawn(async move {
                    let _permit = sem_c.acquire_owned().await.map_err(|e| e.to_string())?;
                    let data = fetch_segment(
                        &client_c,
                        seg,
                        &headers_c,
                        &cache_c,
                        retries,
                        &limiter_c,
                        control_c.as_deref(),
                    )
                    .await?;
                    Ok((idx, data))
                });
            }

            let joined = join_set
                .join_next()
                .await
                .ok_or_else(|| "HLS worker set ended unexpectedly".to_string())?;
            let (idx, data) = joined.map_err(|e| format!("HLS worker panicked: {e}"))??;
            reorder.insert(idx, data);

            while let Some(buf) = reorder.remove(&state.next_index) {
                file.write_all(&buf).await.map_err(|e| e.to_string())?;
                state.bytes_written += buf.len() as u64;
                state.next_index += 1;
                flushed_since_ckpt += 1;

                let est_total = (state.bytes_written as u128 * total_segments as u128
                    / state.next_index.max(1) as u128) as u64;
                emit_progress(
                    params.transfer_id.as_deref(),
                    state.bytes_written,
                    Some(est_total.max(state.bytes_written)),
                );
            }

            if flushed_since_ckpt >= CHECKPOINT_INTERVAL {
                file.flush().await.map_err(|e| e.to_string())?;
                file.sync_data().await.map_err(|e| e.to_string())?;
                write_resume_state(&state_path, &state).await?;
                flushed_since_ckpt = 0;
            }
        }
        Ok(())
    }
    .await;

    if let Err(err) = result {
        join_set.abort_all();
        let _ = file.flush().await;
        let _ = file.sync_data().await;
        if err == session::CANCELED_MESSAGE {
            let _ = fs::remove_file(&part_path).await;
            let _ = fs::remove_file(&state_path).await;
        } else {
            let _ = write_resume_state(&state_path, &state).await;
        }
        return Err(err);
    }

    // 5. Finalize atomically.
    file.flush().await.map_err(|e| e.to_string())?;
    file.sync_all().await.map_err(|e| e.to_string())?;
    drop(file);

    storage::clear_readonly_if_exists(&destination);
    checkpoint::replace(&part_path, &destination)?;
    let _ = fs::remove_file(&state_path).await;
    if params.mark_of_the_web.unwrap_or(true) {
        let referrer = params.referrer_url.as_deref().or_else(|| {
            params
                .headers
                .iter()
                .find(|(k, _)| k.eq_ignore_ascii_case("referer"))
                .map(|(_, v)| v.as_str())
        });
        if let Err(err) = storage::write_zone_identifier(&destination, Some(&params.url), referrer) {
            eprintln!("[MOTW_WRITE_FAILED] {}: {err}", destination.display());
        }
    }
    storage::notify_explorer_dir_updated(&destination);

    let sha256 = hash_file_sha256(&destination).await?;
    Ok(HlsResult {
        path: destination.to_string_lossy().into_owned(),
        bytes: state.bytes_written,
        segments: total_segments,
        container_hint: playlist.container_hint,
        sha256,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_vod_ts_and_byterange() {
        let base = Url::parse("https://cdn.example/video/index.m3u8").unwrap();
        let text = "#EXTM3U\n#EXT-X-VERSION:4\n#EXT-X-TARGETDURATION:6\n\
                    #EXTINF:6.0,\n#EXT-X-BYTERANGE:100@0\nseg.ts\n\
                    #EXTINF:6.0,\n#EXT-X-BYTERANGE:200\nseg.ts\n\
                    #EXT-X-ENDLIST\n";
        let pl = parse_media_playlist(text, &base).unwrap();
        assert_eq!(pl.container_hint, "ts");
        assert_eq!(pl.segments.len(), 2);
        assert_eq!(pl.segments[0].byte_range, Some(ByteRange { offset: 0, length: 100 }));
        assert_eq!(pl.segments[1].byte_range, Some(ByteRange { offset: 100, length: 200 }));
    }

    #[test]
    fn parses_fmp4_map_and_aes128() {
        let base = Url::parse("https://cdn.example/v/pl.m3u8").unwrap();
        let text = "#EXTM3U\n#EXT-X-MEDIA-SEQUENCE:5\n\
                    #EXT-X-MAP:URI=\"init.mp4\"\n\
                    #EXT-X-KEY:METHOD=AES-128,URI=\"key.bin\"\n\
                    #EXTINF:4.0,\n0.m4s\n#EXT-X-ENDLIST\n";
        let pl = parse_media_playlist(text, &base).unwrap();
        assert_eq!(pl.container_hint, "fmp4");
        assert_eq!(pl.init.as_ref().unwrap().url, "https://cdn.example/v/init.mp4");
        let k = pl.segments[0].key.as_ref().unwrap();
        assert_eq!(k.uri, "https://cdn.example/v/key.bin");
        assert_eq!(k.iv, seq_iv(5));
    }

    #[test]
    fn rejects_live_ll_hls_and_drm() {
        let base = Url::parse("https://cdn.example/live.m3u8").unwrap();
        let live = "#EXTM3U\n#EXTINF:2.0,\na.ts\n";
        assert!(parse_media_playlist(live, &base).unwrap_err().starts_with(HLS_UNSUPPORTED_PREFIX));

        let drm = "#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI=\"k\"\n#EXTINF:2.0,\na.ts\n#EXT-X-ENDLIST\n";
        assert!(parse_media_playlist(drm, &base).unwrap_err().starts_with(HLS_UNSUPPORTED_PREFIX));

        let ll = "#EXTM3U\n#EXT-X-PART:DURATION=0.5,URI=\"p.m4s\"\n#EXT-X-ENDLIST\n";
        assert!(parse_media_playlist(ll, &base).unwrap_err().starts_with(HLS_UNSUPPORTED_PREFIX));
    }

    #[test]
    fn selects_master_variant_by_bandwidth() {
        let base = Url::parse("https://cdn.example/master.m3u8").unwrap();
        let m = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=800000\nlow.m3u8\n\
                 #EXT-X-STREAM-INF:BANDWIDTH=2500000\nhigh.m3u8\n";
        assert_eq!(select_master_variant(m, &base, None).unwrap(), "https://cdn.example/high.m3u8");
        assert_eq!(select_master_variant(m, &base, Some(1_000_000)).unwrap(), "https://cdn.example/low.m3u8");
    }

    #[test]
    fn roundtrips_aes128_decrypt() {
        use cbc::cipher::BlockEncryptMut;
        let key = [0x42u8; 16];
        let iv = [0x01u8; 16];
        let msg = b"hello hls segment payload!";
        let mut buf = vec![0u8; 32];
        buf[..msg.len()].copy_from_slice(msg);
        let ct = cbc::Encryptor::<Aes128>::new((&key).into(), (&iv).into())
            .encrypt_padded_mut::<Pkcs7>(&mut buf, msg.len())
            .unwrap()
            .to_vec();
        assert_eq!(decrypt_aes128(ct, &key, &iv).unwrap(), msg);
    }
}

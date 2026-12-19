//! Defensive HTTP Range ZIP central-directory inspector for Remote ZIP Preview.
//!
//! Reads only the tail of a remote `.zip` (EOCD + central directory) using HTTP
//! Range requests, validates every offset/size/name strictly (rejecting ZIP-bomb
//! overlaps, `..` traversal, absolute/drive/ADS paths, control chars, symlinks,
//! encrypted entries, and multi-disk archives), and returns a clean entry listing.

use reqwest::header::{HeaderMap, RANGE};
use reqwest::{Client, StatusCode};
use serde::Serialize;

pub const MAX_DIRECTORY_BYTES: u64 = 32 * 1024 * 1024;
pub const MAX_ENTRIES: usize = 100_000;
pub const MAX_NAME_BYTES: usize = 4096;
const EOCD_SIG: u32 = 0x0605_4b50;
const CD_SIG: u32 = 0x0201_4b50;
const TAIL_PROBE_BYTES: u64 = 65_536 + 22;

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct RemoteZipEntry {
    pub name: String,
    pub compressed_size: u64,
    pub uncompressed_size: u64,
    pub method: u16,
    pub crc32: u32,
    pub local_header_offset: u64,
}

#[derive(Debug, Clone, Serialize)]
pub struct RemoteZipListing {
    pub archive_size: u64,
    pub entries: Vec<RemoteZipEntry>,
    pub skipped_unsafe: usize,
    pub skipped_encrypted: usize,
    pub skipped_unsupported: usize,
}

fn le_u16(b: &[u8], o: usize) -> Option<u16> {
    Some(u16::from_le_bytes(b.get(o..o + 2)?.try_into().ok()?))
}
fn le_u32(b: &[u8], o: usize) -> Option<u32> {
    Some(u32::from_le_bytes(b.get(o..o + 4)?.try_into().ok()?))
}

fn is_safe_entry_name(name: &str) -> bool {
    if name.is_empty() || name.len() > MAX_NAME_BYTES || name.contains('\0') {
        return false;
    }
    if name.chars().any(char::is_control) {
        return false;
    }
    let norm = name.replace('\\', "/");
    if norm.starts_with('/') || norm.contains(':') {
        return false;
    }
    for part in norm.split('/') {
        if part == ".." || (!part.is_empty() && part != "." && part.trim_end_matches(['.', ' ']).is_empty()) {
            return false;
        }
    }
    true
}

/// Parse an EOCD record from the trailing bytes of a ZIP file.
/// Returns `(cd_offset, cd_size, entry_count)`.
pub fn parse_eocd(tail: &[u8]) -> Result<(u64, u64, usize), String> {
    if tail.len() < 22 {
        return Err("ZIP tail too short for EOCD".into());
    }
    let search_start = tail.len().saturating_sub(65_557);
    let mut pos = None;
    for i in (search_start..=tail.len() - 22).rev() {
        if le_u32(tail, i) == Some(EOCD_SIG) {
            let comment_len = le_u16(tail, i + 20).unwrap_or(0) as usize;
            if i + 22 + comment_len == tail.len() {
                pos = Some(i);
                break;
            }
        }
    }
    let i = pos.ok_or("EOCD signature not found")?;
    let disk_no = le_u16(tail, i + 4).unwrap_or(0);
    let cd_disk = le_u16(tail, i + 6).unwrap_or(0);
    if disk_no != 0 || cd_disk != 0 {
        return Err("multi-disk ZIP archives are not supported".into());
    }
    let count = le_u16(tail, i + 10).unwrap_or(0) as usize;
    let cd_size = le_u32(tail, i + 12).unwrap_or(0) as u64;
    let cd_offset = le_u32(tail, i + 16).unwrap_or(0) as u64;
    if cd_size == u32::MAX as u64 || cd_offset == u32::MAX as u64 || count == u16::MAX as usize {
        return Err("ZIP64 remote preview is not supported in this build".into());
    }
    if cd_size > MAX_DIRECTORY_BYTES {
        return Err("ZIP central directory exceeds safety limit".into());
    }
    if count > MAX_ENTRIES {
        return Err("ZIP entry count exceeds safety limit".into());
    }
    Ok((cd_offset, cd_size, count))
}

/// Parse and defensively validate a ZIP central directory buffer.
pub fn parse_central_directory(cd: &[u8], cd_offset: u64, expected_count: usize) -> Result<RemoteZipListing, String> {
    let mut cur = 0usize;
    let mut entries = Vec::with_capacity(expected_count.min(1024));
    let mut spans: Vec<(u64, u64)> = Vec::new();
    let mut skipped_unsafe = 0usize;
    let mut skipped_encrypted = 0usize;
    let mut skipped_unsupported = 0usize;

    for _ in 0..expected_count {
        if le_u32(cd, cur) != Some(CD_SIG) {
            return Err("invalid central directory record signature".into());
        }
        let flags = le_u16(cd, cur + 8).ok_or("truncated CD flags")?;
        let method = le_u16(cd, cur + 10).ok_or("truncated CD method")?;
        let crc32 = le_u32(cd, cur + 16).ok_or("truncated CD crc32")?;
        let compressed_size = le_u32(cd, cur + 20).ok_or("truncated CD csize")? as u64;
        let uncompressed_size = le_u32(cd, cur + 24).ok_or("truncated CD usize")? as u64;
        let name_len = le_u16(cd, cur + 28).ok_or("truncated CD name_len")? as usize;
        let extra_len = le_u16(cd, cur + 30).ok_or("truncated CD extra_len")? as usize;
        let comment_len = le_u16(cd, cur + 32).ok_or("truncated CD comment_len")? as usize;
        let ext_attr = le_u32(cd, cur + 38).ok_or("truncated CD ext_attr")?;
        let local_offset = le_u32(cd, cur + 42).ok_or("truncated CD offset")? as u64;

        let name_start = cur + 46;
        let name_end = name_start + name_len;
        let next = name_end + extra_len + comment_len;
        let name_bytes = cd.get(name_start..name_end).ok_or("truncated CD name")?;
        if next > cd.len() {
            return Err("truncated CD record".into());
        }
        cur = next;

        let name = String::from_utf8_lossy(name_bytes).into_owned();
        if name.ends_with('/') {
            continue;
        }
        let unix_mode = ext_attr >> 16;
        if (unix_mode & 0o170000) == 0o120000 || !is_safe_entry_name(&name) {
            skipped_unsafe += 1;
            continue;
        }
        if (flags & 0x1) != 0 {
            skipped_encrypted += 1;
            continue;
        }
        if method != 0 && method != 8 {
            skipped_unsupported += 1;
            continue;
        }
        if local_offset >= cd_offset {
            return Err("ZIP entry offset lies past central directory".into());
        }
        let end_est = local_offset.saturating_add(30).saturating_add(compressed_size);
        if end_est > cd_offset {
            return Err("ZIP entry payload overlaps central directory".into());
        }
        spans.push((local_offset, end_est));
        entries.push(RemoteZipEntry {
            name,
            compressed_size,
            uncompressed_size,
            method,
            crc32,
            local_header_offset: local_offset,
        });
    }

    // Reject overlapping member payloads (ZIP-bomb defense).
    spans.sort_unstable();
    for w in spans.windows(2) {
        if w[1].0 < w[0].1 {
            return Err("ZIP entries overlap (rejected as potential ZIP bomb)".into());
        }
    }

    Ok(RemoteZipListing {
        archive_size: cd_offset,
        entries,
        skipped_unsafe,
        skipped_encrypted,
        skipped_unsupported,
    })
}

/// Fetch a remote ZIP's central directory over HTTP Range without downloading the archive.
#[allow(dead_code)]
pub async fn list_remote_zip(
    client: &Client,
    url: &str,
    headers: &HeaderMap,
) -> Result<RemoteZipListing, String> {
    let head = client.head(url).headers(headers.clone()).send().await.map_err(|e| e.to_string())?;
    let total_size = head
        .headers()
        .get(reqwest::header::CONTENT_LENGTH)
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.parse::<u64>().ok())
        .filter(|&n| n >= 22)
        .ok_or("origin did not publish archive Content-Length")?;
    let tail_start = total_size.saturating_sub(TAIL_PROBE_BYTES);
    let tail_resp = client
        .get(url)
        .headers(headers.clone())
        .header(RANGE, format!("bytes={tail_start}-{}", total_size - 1))
        .send()
        .await
        .map_err(|e| e.to_string())?;
    if tail_resp.status() != StatusCode::PARTIAL_CONTENT {
        return Err("origin does not support HTTP Range requests".into());
    }
    let tail = tail_resp.bytes().await.map_err(|e| e.to_string())?;
    let (cd_offset, cd_size, count) = parse_eocd(&tail)?;
    if cd_offset.saturating_add(cd_size) > total_size {
        return Err("ZIP central directory extends past end of file".into());
    }
    let cd_bytes = if cd_offset >= tail_start && (cd_offset - tail_start) as usize + cd_size as usize <= tail.len() {
        let s = (cd_offset - tail_start) as usize;
        tail[s..s + cd_size as usize].to_vec()
    } else {
        let cd_resp = client
            .get(url)
            .headers(headers.clone())
            .header(RANGE, format!("bytes={cd_offset}-{}", cd_offset + cd_size - 1))
            .send()
            .await
            .map_err(|e| e.to_string())?;
        if cd_resp.status() != StatusCode::PARTIAL_CONTENT {
            return Err("origin refused Range request for ZIP central directory".into());
        }
        cd_resp.bytes().await.map_err(|e| e.to_string())?.to_vec()
    };
    let mut listing = parse_central_directory(&cd_bytes, cd_offset, count)?;
    listing.archive_size = total_size;
    Ok(listing)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn push_cd_entry(buf: &mut Vec<u8>, name: &str, offset: u32, csize: u32, usize_val: u32, flags: u16, method: u16) {
        buf.extend_from_slice(&CD_SIG.to_le_bytes());
        buf.extend_from_slice(&20u16.to_le_bytes()); // ver made by
        buf.extend_from_slice(&20u16.to_le_bytes()); // ver needed
        buf.extend_from_slice(&flags.to_le_bytes());
        buf.extend_from_slice(&method.to_le_bytes());
        buf.extend_from_slice(&0u32.to_le_bytes()); // time/date
        buf.extend_from_slice(&0x1234_5678u32.to_le_bytes()); // crc
        buf.extend_from_slice(&csize.to_le_bytes());
        buf.extend_from_slice(&usize_val.to_le_bytes());
        buf.extend_from_slice(&(name.len() as u16).to_le_bytes());
        buf.extend_from_slice(&0u16.to_le_bytes()); // extra
        buf.extend_from_slice(&0u16.to_le_bytes()); // comment
        buf.extend_from_slice(&0u16.to_le_bytes()); // disk
        buf.extend_from_slice(&0u16.to_le_bytes()); // int attr
        buf.extend_from_slice(&0u32.to_le_bytes()); // ext attr
        buf.extend_from_slice(&offset.to_le_bytes());
        buf.extend_from_slice(name.as_bytes());
    }

    #[test]
    fn parses_valid_and_filters_unsafe_encrypted_unsupported() {
        let mut cd = Vec::new();
        push_cd_entry(&mut cd, "docs/readme.txt", 0, 10, 10, 0, 0);
        push_cd_entry(&mut cd, "../evil.txt", 100, 10, 10, 0, 0);
        push_cd_entry(&mut cd, "secret.bin", 200, 10, 10, 1, 8);
        push_cd_entry(&mut cd, "bzip.bin", 300, 10, 10, 0, 12);
        let listing = parse_central_directory(&cd, 1000, 4).unwrap();
        assert_eq!(listing.entries.len(), 1);
        assert_eq!(listing.entries[0].name, "docs/readme.txt");
        assert_eq!(listing.skipped_unsafe, 1);
        assert_eq!(listing.skipped_encrypted, 1);
        assert_eq!(listing.skipped_unsupported, 1);
    }

    #[test]
    fn rejects_overlapping_entries() {
        let mut cd = Vec::new();
        push_cd_entry(&mut cd, "a.bin", 0, 100, 100, 0, 0);
        push_cd_entry(&mut cd, "b.bin", 50, 100, 100, 0, 0);
        let err = parse_central_directory(&cd, 500, 2).unwrap_err();
        assert!(err.contains("overlap"));
    }
}

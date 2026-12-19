//! Multi-`Last-Modified` CDN byte-comparison validator.
//!
//! CDNs without `ETag` sometimes serve identical replicas with distinct
//! `Last-Modified` timestamps across edge nodes. Instead of aborting resume
//! as "file changed on server" whenever `If-Range` disagrees, sample three
//! small byte ranges (start, middle, end) and compare them directly against
//! the local `.part` file. Only when every sample matches byte-for-byte may
//! the caller record the alternate validator and omit `If-Range`.

use reqwest::header::HeaderMap;
use reqwest::{Client, StatusCode};
use std::io::{Read, Seek, SeekFrom};
use std::path::Path;

/// Bytes sampled at each offset (start, middle, end).
pub const SAMPLE_LEN: u64 = 256;

/// Compute up to three inclusive `(start, end)` sample ranges covering start,
/// middle, and end of a `size`-byte file. Ranges are clamped and deduplicated
/// for tiny files.
pub fn sample_offsets(size: u64) -> Vec<(u64, u64)> {
    if size == 0 {
        return Vec::new();
    }
    if size <= SAMPLE_LEN {
        return vec![(0, size - 1)];
    }
    let len = SAMPLE_LEN.min(size);
    let candidates = [
        (0, len - 1),
        (size / 2 - len / 2, size / 2 - len / 2 + len - 1),
        (size - len, size - 1),
    ];
    let mut out: Vec<(u64, u64)> = Vec::with_capacity(3);
    for (s, e) in candidates {
        let clamped_e = e.min(size - 1);
        if out.iter().all(|&(ps, pe)| clamped_e < ps || s > pe) {
            out.push((s, clamped_e));
        }
    }
    out.sort_unstable();
    out
}

/// Compare local bytes in `part_path` against remote `Range` responses at
/// `sample_offsets(size)`. Returns `Ok(true)` only if every sample returned
/// HTTP 206 with byte-identical data.
pub async fn verify_same_bytes(
    client: &Client,
    url: &str,
    headers: &HeaderMap,
    part_path: &Path,
    size: u64,
) -> Result<bool, String> {
    let offsets = sample_offsets(size);
    if offsets.is_empty() {
        return Ok(false);
    }
    let mut file = std::fs::File::open(part_path).map_err(|e| e.to_string())?;
    for (start, end) in offsets {
        let expected_len = (end - start + 1) as usize;
        let mut local = vec![0u8; expected_len];
        file.seek(SeekFrom::Start(start)).map_err(|e| e.to_string())?;
        if let Err(err) = file.read_exact(&mut local) {
            eprintln!("[VALIDATOR_BYTE_CHECK] local read failed at {start}-{end}: {err}");
            return Ok(false);
        }
        let resp = client
            .get(url)
            .headers(headers.clone())
            .header(reqwest::header::RANGE, format!("bytes={start}-{end}"))
            .send()
            .await
            .map_err(|e| e.to_string())?;
        if resp.status() != StatusCode::PARTIAL_CONTENT {
            eprintln!(
                "[VALIDATOR_BYTE_CHECK] edge returned HTTP {} instead of 206 at {start}-{end}",
                resp.status()
            );
            return Ok(false);
        }
        let remote = resp.bytes().await.map_err(|e| e.to_string())?;
        if remote.len() != expected_len || remote.as_ref() != local.as_slice() {
            eprintln!("[VALIDATOR_BYTE_CHECK] mismatch at {start}-{end}");
            return Ok(false);
        }
    }
    eprintln!("[VALIDATOR_BYTE_CHECK] all sample ranges matched for {url}");
    Ok(true)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sample_offsets_covers_start_mid_end_and_dedups_tiny_files() {
        assert!(sample_offsets(0).is_empty());
        assert_eq!(sample_offsets(100), vec![(0, 99)]);
        assert_eq!(sample_offsets(256), vec![(0, 255)]);

        let big = sample_offsets(10_000);
        assert_eq!(big.len(), 3);
        assert_eq!(big[0], (0, 255));
        assert_eq!(big[2], (10_000 - 256, 9_999));
        assert!(big[0].1 < big[1].0 && big[1].1 < big[2].0);
    }

    #[tokio::test]
    async fn verify_same_bytes_accepts_match_and_rejects_diff() {
        use tokio::io::{AsyncReadExt, AsyncWriteExt};
        let payload: Vec<u8> = (0..4096u32).map(|i| (i % 251) as u8).collect();
        let tmp = std::env::temp_dir().join(format!("mossdl_val_chk_{}.part", std::process::id()));
        std::fs::write(&tmp, &payload).unwrap();

        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let body = payload.clone();
        let server = tokio::spawn(async move {
            for _ in 0..6 {
                let Ok((mut sock, _)) = listener.accept().await else { break };
                let mut buf = [0u8; 2048];
                let n = sock.read(&mut buf).await.unwrap_or(0);
                if n == 0 { continue; }
                let req = String::from_utf8_lossy(&buf[..n]);
                let range_line = req.lines().find(|l| l.to_ascii_lowercase().starts_with("range:"));
                if let Some(line) = range_line {
                    let spec = line.split("bytes=").nth(1).unwrap_or("").trim();
                    let (a, b) = spec.split_once('-').unwrap();
                    let s: usize = a.parse().unwrap();
                    let e: usize = b.parse().unwrap();
                    let slice = &body[s..=e];
                    let hdr = format!(
                        "HTTP/1.1 206 Partial Content\r\nContent-Range: bytes {s}-{e}/{}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                        body.len(), slice.len()
                    );
                    let _ = sock.write_all(hdr.as_bytes()).await;
                    let _ = sock.write_all(slice).await;
                }
            }
        });

        let client = Client::builder().http1_only().build().unwrap();
        let url = format!("http://{addr}/file.bin");
        assert!(verify_same_bytes(&client, &url, &HeaderMap::new(), &tmp, payload.len() as u64).await.unwrap());

        // Mutate one byte in the middle sample; check must reject.
        let mut altered = payload.clone();
        altered[2048] ^= 0xff;
        std::fs::write(&tmp, &altered).unwrap();
        assert!(!verify_same_bytes(&client, &url, &HeaderMap::new(), &tmp, payload.len() as u64).await.unwrap());

        server.abort();
        let _ = std::fs::remove_file(&tmp);
    }
}

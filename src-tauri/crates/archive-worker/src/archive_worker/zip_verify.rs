//! Zero-disk-write ZIP integrity verification with exact damaged byte-span reporting.
//!
//! Used by `test` on single-file ZIPs so corrupted entries are caught without
//! wasting disk writes to a temp directory, and so `transfer-core::repair` can
//! re-download only the damaged byte ranges (+64 B overlap) when the origin
//! supports HTTP Range and validators match.

use serde::Serialize;
use std::fs::File;
use std::io::{self, Read};
use std::path::Path;
use zip::ZipArchive;

#[derive(Debug, Clone, Serialize, PartialEq, Eq)]
pub struct DamagedZipEntry {
    pub name: String,
    pub start: u64,
    pub end: u64,
    pub reason: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct ZipVerifyReport {
    pub format: &'static str,
    pub valid: bool,
    pub checked_entries: u64,
    pub expanded_bytes: u64,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub damaged_entries: Vec<DamagedZipEntry>,
    /// Merged inclusive-start, exclusive-end byte spans covering every damaged entry.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub damaged_spans: Vec<(u64, u64)>,
}

/// Stream-verify every entry of a single-file ZIP archive directly into `io::sink()`.
/// Returns exact damaged entry byte spans computed from each entry's local header
/// offset and the next entry/central-directory start.
pub fn verify_zip_with_spans(path: &Path, password: Option<&[u8]>) -> Result<ZipVerifyReport, String> {
    let file = File::open(path).map_err(|e| e.to_string())?;
    let file_len = file.metadata().map_err(|e| e.to_string())?.len();
    let mut archive = ZipArchive::new(file).map_err(|e| e.to_string())?;
    let count = archive.len();
    let cd_start = archive.central_directory_start();

    // Collect local header offsets so each entry's upper bound is bounded tightly.
    let mut offsets: Vec<(usize, u64)> = Vec::with_capacity(count);
    for i in 0..count {
        if let Ok(entry) = archive.by_index_raw(i) {
            offsets.push((i, entry.header_start()));
        }
    }
    offsets.sort_by_key(|&(_, off)| off);
    let mut end_by_index = vec![cd_start.min(file_len); count];
    for pair in offsets.windows(2) {
        let (idx, _) = pair[0];
        let (_, next_off) = pair[1];
        end_by_index[idx] = next_off.min(file_len);
    }

    let mut checked = 0u64;
    let mut expanded = 0u64;
    let mut damaged: Vec<DamagedZipEntry> = Vec::new();
    let mut buf = vec![0u8; 64 * 1024];

    for i in 0..count {
        let res = match password {
            Some(pw) => archive.by_index_decrypt(i, pw),
            None => archive.by_index(i),
        };
        let mut entry = match res {
            Ok(e) => e,
            Err(err) => {
                damaged.push(DamagedZipEntry {
                    name: format!("#{i}"),
                    start: 0,
                    end: end_by_index[i],
                    reason: err.to_string(),
                });
                continue;
            }
        };
        if entry.is_dir() {
            continue;
        }
        let name = entry
            .name()
            .map(|c| c.into_owned())
            .unwrap_or_else(|_| format!("#{i}"));
        let start = entry.header_start().min(file_len);
        let end = end_by_index[i].max(start);
        checked += 1;
        let mut entry_bytes = 0u64;
        loop {
            match entry.read(&mut buf) {
                Ok(0) => break,
                Ok(n) => {
                    entry_bytes = entry_bytes.saturating_add(n as u64);
                }
                Err(err) => {
                    damaged.push(DamagedZipEntry {
                        name,
                        start,
                        end,
                        reason: err.to_string(),
                    });
                    break;
                }
            }
        }
        expanded = expanded.saturating_add(entry_bytes);
    }

    let spans = merge_spans(damaged.iter().map(|d| (d.start, d.end)).collect());
    let _ = io::sink();
    Ok(ZipVerifyReport {
        format: "zip",
        valid: damaged.is_empty(),
        checked_entries: checked,
        expanded_bytes: expanded,
        damaged_entries: damaged,
        damaged_spans: spans,
    })
}

fn merge_spans(mut spans: Vec<(u64, u64)>) -> Vec<(u64, u64)> {
    spans.retain(|&(s, e)| e > s);
    spans.sort_unstable();
    let mut merged: Vec<(u64, u64)> = Vec::new();
    for (s, e) in spans {
        if let Some(last) = merged.last_mut() {
            if s <= last.1 {
                last.1 = last.1.max(e);
                continue;
            }
        }
        merged.push((s, e));
    }
    merged
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    use zip::write::SimpleFileOptions;
    use zip::{CompressionMethod, ZipWriter};

    fn make_zip(path: &Path, entries: &[(&str, &[u8])]) {
        let f = File::create(path).unwrap();
        let mut w = ZipWriter::new(f);
        let opts = SimpleFileOptions::default().compression_method(CompressionMethod::Stored);
        for &(name, data) in entries {
            w.start_file(name, opts).unwrap();
            w.write_all(data).unwrap();
        }
        w.finish().unwrap();
    }

    #[test]
    fn verifies_valid_and_reports_exact_damaged_span() {
        let dir = std::env::temp_dir().join(format!("mossdl_zip_verify_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let zip_path = dir.join("test.zip");
        let payload_b = vec![b'B'; 4096];
        make_zip(&zip_path, &[("good.txt", b"hello world"), ("bad.bin", &payload_b)]);

        let ok = verify_zip_with_spans(&zip_path, None).unwrap();
        assert!(ok.valid);
        assert_eq!(ok.checked_entries, 2);
        assert!(ok.damaged_spans.is_empty());

        // Corrupt a byte strictly inside `bad.bin`'s payload.
        let mut raw = std::fs::read(&zip_path).unwrap();
        let pos = raw.windows(8).position(|w| w == b"BBBBBBBB").unwrap() + 100;
        raw[pos] ^= 0xff;
        std::fs::write(&zip_path, &raw).unwrap();

        let bad = verify_zip_with_spans(&zip_path, None).unwrap();
        assert!(!bad.valid);
        assert_eq!(bad.damaged_entries.len(), 1);
        assert_eq!(bad.damaged_entries[0].name, "bad.bin");
        assert_eq!(bad.damaged_spans.len(), 1);
        assert!(bad.damaged_spans[0].0 < pos as u64 && (pos as u64) < bad.damaged_spans[0].1);

        let _ = std::fs::remove_dir_all(&dir);
    }
}

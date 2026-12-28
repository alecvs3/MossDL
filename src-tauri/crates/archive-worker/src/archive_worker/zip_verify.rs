//! Zero-disk-write ZIP integrity verification with exact damaged byte-span reporting,
//! powered directly by `mossdl-archive` (no runtime `zip` crate dependency).

use serde::Serialize;
use std::path::Path;
use std::sync::atomic::AtomicBool;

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

/// Stream-verify every entry of a single-file ZIP archive directly in memory.
pub fn verify_zip_with_spans(
    path: &Path,
    password: Option<&str>,
    cancel: Option<&AtomicBool>,
) -> Result<ZipVerifyReport, String> {
    let report = mossdl_archive::Archive::verify_zip_with_spans(path, password, cancel)
        .map_err(|e| e.to_string())?;
    Ok(ZipVerifyReport {
        format: "zip",
        valid: report.valid,
        checked_entries: report.checked_entries,
        expanded_bytes: report.expanded_bytes,
        damaged_entries: report
            .damaged_entries
            .into_iter()
            .map(|d| DamagedZipEntry {
                name: d.name,
                start: d.start,
                end: d.end,
                reason: d.reason,
            })
            .collect(),
        damaged_spans: report.damaged_spans,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs::File;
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

        let ok = verify_zip_with_spans(&zip_path, None, None).unwrap();
        assert!(ok.valid);
        assert_eq!(ok.checked_entries, 2);
        assert!(ok.damaged_spans.is_empty());

        let mut raw = std::fs::read(&zip_path).unwrap();
        let pos = raw.windows(8).position(|w| w == b"BBBBBBBB").unwrap() + 100;
        raw[pos] ^= 0xff;
        std::fs::write(&zip_path, &raw).unwrap();

        let bad = verify_zip_with_spans(&zip_path, None, None).unwrap();
        assert!(!bad.valid);
        assert_eq!(bad.damaged_entries.len(), 1);
        assert_eq!(bad.damaged_entries[0].name, "bad.bin");
        assert_eq!(bad.damaged_spans.len(), 1);
        assert!(bad.damaged_spans[0].0 < pos as u64 && (pos as u64) < bad.damaged_spans[0].1);

        let _ = std::fs::remove_dir_all(&dir);
    }
}

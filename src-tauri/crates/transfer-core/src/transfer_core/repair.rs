//! Partial repair of damaged single-file downloads (e.g., CRC-failed ZIPs).
//!
//! Converts a finished file back into a `.part` file whose `Journal` marks
//! every byte complete **except** each damaged span widened backward by
//! `OVERLAP_BYTES` (64 B). Resuming via normal `transfer-core` re-fetches
//! only those byte ranges under the original validators, catching changed
//! server files instead of silently mixing versions.

use crate::checkpoint::Journal;
use std::fs::{self, File};
use std::path::Path;

/// Leading overlap re-downloaded before each damaged range so a server that
/// changed without updating validators fails the overlap check.
pub const OVERLAP_BYTES: u64 = 64;

/// Normalize, widen by `OVERLAP_BYTES`, clamp to `file_size`, and merge
/// damaged half-open `[start, end)` byte spans.
pub fn plan_repair_ranges(file_size: u64, damaged_spans: &[(u64, u64)]) -> Vec<(u64, u64)> {
    if file_size == 0 {
        return Vec::new();
    }
    let mut widened: Vec<(u64, u64)> = damaged_spans
        .iter()
        .filter_map(|&(s, e)| {
            let start = s.saturating_sub(OVERLAP_BYTES).min(file_size);
            let end = e.min(file_size);
            (end > start).then_some((start, end))
        })
        .collect();
    widened.sort_unstable();
    let mut merged: Vec<(u64, u64)> = Vec::new();
    for (s, e) in widened {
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

/// Invert missing spans `[start, end)` into the sorted complete ranges to keep
/// inside a `Journal`.
pub fn complete_ranges_excluding(file_size: u64, missing: &[(u64, u64)]) -> Vec<(u64, u64)> {
    let mut complete = Vec::new();
    let mut cursor = 0u64;
    for &(s, e) in missing {
        if s > cursor {
            complete.push((cursor, s));
        }
        cursor = cursor.max(e);
    }
    if cursor < file_size {
        complete.push((cursor, file_size));
    }
    complete
}

/// Move `final_path` back to `part_path` and write a durable repair `Journal`
/// marking everything outside `damaged_spans` (widened by `OVERLAP_BYTES`) as
/// complete. Returns the planned missing spans that will be re-downloaded.
#[allow(dead_code)]
pub fn prepare_file_for_repair(
    final_path: &Path,
    part_path: &Path,
    journal_path: &Path,
    identity: String,
    damaged_spans: &[(u64, u64)],
) -> Result<Vec<(u64, u64)>, String> {
    if identity.trim().is_empty() {
        return Err("cannot repair without an origin validator".into());
    }
    let meta = fs::metadata(final_path).map_err(|e| e.to_string())?;
    let file_size = meta.len();
    let missing = plan_repair_ranges(file_size, damaged_spans);
    if missing.is_empty() {
        return Err("no valid damaged byte spans to repair".into());
    }
    fs::rename(final_path, part_path).map_err(|e| e.to_string())?;
    // Open read+write because `sync_data()` (`FlushFileBuffers` on Windows)
    // fails with ERROR_ACCESS_DENIED on a read-only handle.
    let file = fs::OpenOptions::new()
        .read(true)
        .write(true)
        .open(part_path)
        .map_err(|e| e.to_string())?;
    let mut journal = Journal::open(journal_path.to_path_buf(), &file, file_size, identity);
    for (s, e) in complete_ranges_excluding(file_size, &missing) {
        journal.record(s, e - s)?;
    }
    journal.save(&file)?;
    Ok(missing)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn widens_merges_and_inverts_damaged_spans() {
        let missing = plan_repair_ranges(1000, &[(200, 300), (350, 400), (950, 1200)]);
        // (200-64=136..300) and (350-64=286..400) overlap -> merged to (136..400).
        // (950-64=886..1000) clamped to file_size.
        assert_eq!(missing, vec![(136, 400), (886, 1000)]);
        let keep = complete_ranges_excluding(1000, &missing);
        assert_eq!(keep, vec![(0, 136), (400, 886)]);
    }

    #[test]
    fn prepares_part_and_repair_journal_round_trip() {
        let dir = std::env::temp_dir().join(format!("mossdl_repair_test_{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        let final_p = dir.join("pack.zip");
        let part_p = dir.join("pack.zip.part");
        let journal_p = dir.join("pack.zip.part.ranges.json");
        fs::write(&final_p, vec![0xaa; 1024]).unwrap();

        let missing = prepare_file_for_repair(
            &final_p,
            &part_p,
            &journal_p,
            "\"etag-v1\"".into(),
            &[(512, 600)],
        )
        .unwrap();
        assert_eq!(missing, vec![(448, 600)]);
        assert!(!final_p.exists());
        assert!(part_p.exists());
        assert!(journal_p.exists());

        let file = File::open(&part_p).unwrap();
        let reloaded = Journal::open(journal_p, &file, 1024, "\"etag-v1\"".into());
        assert_eq!(reloaded.completed(), 1024 - (600 - 448));
        assert_eq!(reloaded.pending(1), vec![(448, 599)]);

        let _ = fs::remove_dir_all(&dir);
    }
}

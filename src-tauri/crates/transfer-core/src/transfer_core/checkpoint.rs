//! Durable coverage journal. Only the disk writer acknowledges extents.
use serde::{Deserialize, Serialize};
use std::fs::{self, File};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::time::{Duration, Instant, UNIX_EPOCH};

/// The server's version tag for the file. The probe sets it, or the first
/// response when the probe was skipped. Later responses must carry the same one.
pub type FileVersion = std::sync::Arc<std::sync::OnceLock<Option<String>>>;

/// Weak tags do not promise identical bytes, so they do not identify a partial file.
pub fn strong(version: &Option<String>) -> Option<&String> {
    version.as_ref().filter(|tag| !tag.starts_with("W/"))
}

/// Cloned to hand a snapshot to the flusher: the snapshot names only bytes
/// already written, and is saved only after the data file is flushed.
#[derive(Serialize, Deserialize, Clone)]
pub struct Journal {
    schema: u32,
    size: u64,
    identity: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    alt_validators: Vec<String>,
    created_ns: u128,
    ranges: Vec<(u64, u64)>, // half-open, sorted and coalesced
    #[serde(skip)]
    path: PathBuf,
    #[serde(skip)]
    version: FileVersion,
}

fn creation(file: &File) -> u128 {
    file.metadata().and_then(|m| m.created()).ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok()).map(|d| d.as_nanos()).unwrap_or(0)
}

impl Journal {
    /// Bytes the checkpoint at `path` records as saved; 0 without a readable one.
    pub fn saved_bytes(path: &std::path::Path) -> u64 {
        fs::read(path)
            .ok()
            .and_then(|raw| serde_json::from_slice::<Self>(&raw).ok())
            .map_or(0, |journal| journal.completed())
    }

    pub fn open(path: PathBuf, file: &File, size: u64, identity: String) -> Self {
        let created_ns = creation(file);
        if !identity.is_empty() && created_ns != 0 {
            if let Ok(raw) = fs::read(&path) {
                if let Ok(mut old) = serde_json::from_slice::<Self>(&raw) {
                    let mut cursor = 0;
                    let valid = old.ranges.iter().all(|&(start, end)| {
                        let ok = start >= cursor && end > start && end <= size;
                        cursor = end;
                        ok
                    });
                    let aligned_size = size.div_ceil(4096) * 4096;
                    let file_len = file.metadata().map(|m| m.len()).unwrap_or(0);
                    let len_ok = file_len == size || file_len == aligned_size;
                    let id_ok = old.matches_validator(&identity);
                    if old.schema == 1 && id_ok && old.size == size
                        && old.created_ns == created_ns && valid && len_ok {
                        old.path = path;
                        return old;
                    }
                    eprintln!(
                        "[RESUME_INVALIDATED] schema={} id_ok={} size_ok={} created_ok={} valid={} len_ok={} (file_len={} size={})",
                        old.schema, id_ok, old.size == size, old.created_ns == created_ns, valid, len_ok, file_len, size
                    );
                } else {
                    eprintln!("[RESUME_INVALIDATED] corrupt checkpoint JSON");
                }
            }
        }
        Self { schema: 1, size, identity, alt_validators: vec![], created_ns, ranges: vec![], path, version: FileVersion::default() }
    }

    /// Save under the version the transfer learns, which a later resume will look for.
    pub fn follow(mut self, version: FileVersion) -> Self {
        self.version = version;
        self
    }

    /// Record an alternate verified CDN `Last-Modified` validator (after byte-sample proof).
    #[allow(dead_code)]
    pub fn record_alt_validator(&mut self, validator: String) {
        if !validator.is_empty()
            && validator != self.identity
            && !self.alt_validators.iter().any(|v| v == &validator)
        {
            self.alt_validators.push(validator);
        }
    }

    #[allow(dead_code)]
    pub fn matches_validator(&self, validator: &str) -> bool {
        !validator.is_empty()
            && (self.identity == validator || self.alt_validators.iter().any(|v| v == validator))
    }

    pub fn record(&mut self, start: u64, len: u64) -> Result<(), String> {
        let end = start.checked_add(len).ok_or("extent overflow")?;
        if end > self.size { return Err("write outside declared file".into()); }
        if len == 0 { return Ok(()); }
        // Ranges stay sorted and coalesced, so the new extent merges with the
        // run of neighbours it touches: no full sort per write.
        let first = self.ranges.partition_point(|&(_, b)| b < start);
        let last = self.ranges.partition_point(|&(a, _)| a <= end);
        let (mut a, mut b) = (start, end);
        if first < last {
            a = a.min(self.ranges[first].0);
            b = b.max(self.ranges[last - 1].1);
        }
        self.ranges.splice(first..last, std::iter::once((a, b)));
        Ok(())
    }

    pub fn completed(&self) -> u64 { self.ranges.iter().map(|(a, b)| b - a).sum() }

    pub fn pending(&self, width: usize) -> Vec<(u64, u64)> {
        let chunk = self.size.div_ceil(width.max(1) as u64).max(1);
        let mut output = vec![];
        let mut cursor = 0;
        for &(a, b) in self.ranges.iter().chain(std::iter::once(&(self.size, self.size))) {
            while cursor < a {
                let end = cursor.saturating_add(chunk).min(a);
                output.push((cursor, end - 1));
                cursor = end;
            }
            cursor = b;
        }
        output
    }

    pub fn save(&self, file: &File) -> Result<(), String> {
        file.sync_data().map_err(|e| format!("checkpoint data sync failed: {e}"))?;
        let temporary = self.path.with_extension("json.tmp");
        let mut out = File::create(&temporary).map_err(|e| format!("checkpoint create failed: {e}"))?;
        let mut saved = self.clone();
        if let Some(tag) = self.version.get().and_then(strong) {
            saved.identity = format!("{}:{tag}", self.size);
        }
        out.write_all(&serde_json::to_vec(&saved).map_err(|e| e.to_string())?)
            .map_err(|e| format!("checkpoint write failed: {e}"))?;
        out.sync_all().map_err(|e| format!("checkpoint journal sync failed: {e}"))?;
        drop(out);
        replace(&temporary, &self.path).map_err(|e| format!("checkpoint replace failed: {e}"))
    }
}

pub fn replace(source: &Path, destination: &Path) -> Result<(), String> {
    #[cfg(windows)]
    {
        use std::os::windows::ffi::OsStrExt;
        #[link(name = "kernel32")]
        extern "system" { fn MoveFileExW(a: *const u16, b: *const u16, flags: u32) -> i32; }
        let a: Vec<u16> = source.as_os_str().encode_wide().chain(Some(0)).collect();
        let b: Vec<u16> = destination.as_os_str().encode_wide().chain(Some(0)).collect();
        // Drop MOVEFILE_WRITE_THROUGH (0x8): data durability is already ensured by
        // FlushFileBuffers/sync_data() before rename; write-through forced a second
        // full NTFS journal flush on every file rename. Retry briefly on AV sharing locks.
        for attempt in 0..6u32 {
            if unsafe { MoveFileExW(a.as_ptr(), b.as_ptr(), 0x1) } != 0 {
                return Ok(());
            }
            let err = std::io::Error::last_os_error();
            let raw = err.raw_os_error().unwrap_or(0);
            if (raw == 5 || raw == 32) && attempt < 5 {
                std::thread::sleep(Duration::from_millis(25 * (attempt as u64 + 1)));
                continue;
            }
            return Err(err.to_string());
        }
        Err("MoveFileExW retries exhausted".into())
    }
    #[cfg(not(windows))]
    { fs::rename(source, destination).map_err(|e| e.to_string()) }
}

/// Longest gap between checkpoints while bytes keep arriving.
pub const SYNC_EVERY: Duration = Duration::from_secs(30);
const SYNC_BYTES_MIN: u64 = 1024 * 1024;
const SYNC_BYTES_MAX: u64 = 64 * 1024 * 1024;
/// Flush speed assumed before the first flush has been measured.
const FIRST_SYNC_RATE: f64 = 150.0 * 1024.0 * 1024.0;
/// A flush must finish within this share of the time the hold room lasts.
const HEADROOM: f64 = 0.75;

/// When to make written bytes durable.
///
/// A flush (FlushFileBuffers) runs beside the transfer, but while it runs the
/// disk is busy and received bytes pile up in the hold. So a checkpoint is
/// taken every `size/16` bytes (1-64 MiB) or `SYNC_EVERY`, and only when the
/// predicted flush time fits in the hold room left at the current rate. On a
/// disk that cannot keep up, checkpoints wait instead of stalling the network;
/// completion, pause and cancel always save. A crash loses at most the bytes
/// since the last checkpoint, which resume fetches again.
pub struct FlushBudget {
    sync_bytes: u64,
    pending: u64,
    last: Instant,
    secs_per_byte: f64,
}

impl FlushBudget {
    pub fn new(size: u64, now: Instant) -> Self {
        Self {
            sync_bytes: (size / 16).clamp(SYNC_BYTES_MIN, SYNC_BYTES_MAX),
            pending: 0,
            last: now,
            secs_per_byte: 1.0 / FIRST_SYNC_RATE,
        }
    }

    pub fn wrote(&mut self, bytes: u64) { self.pending += bytes; }

    /// `room` is free hold bytes, `rate` the incoming bytes per second.
    pub fn due(&self, now: Instant, room: u64, rate: f64) -> bool {
        if self.pending == 0 { return false; }
        let by_size = self.pending >= self.sync_bytes;
        let by_time = now.duration_since(self.last) >= SYNC_EVERY;
        if !by_size && !by_time { return false; }
        // Before any throughput sample exists (rate == 0.0 during the opening
        // second), do not treat room_lasts as INFINITY and fire mid-transfer
        // flushes that stall fast transfers; wait for either a measured rate
        // or the periodic SYNC_EVERY deadline.
        if rate <= 0.0 && !by_time { return false; }
        let predicted = self.pending as f64 * self.secs_per_byte;
        let room_lasts = if rate > 0.0 { room as f64 / rate } else { f64::INFINITY };
        predicted <= HEADROOM * room_lasts
    }

    /// A checkpoint was handed to the flusher; returns the bytes it covers.
    pub fn started(&mut self, now: Instant) -> u64 {
        self.last = now;
        std::mem::take(&mut self.pending)
    }

    /// A checkpoint covering `covered` new bytes took `took` to flush.
    pub fn finished(&mut self, covered: u64, took: Duration) {
        if covered >= SYNC_BYTES_MIN {
            self.secs_per_byte = took.as_secs_f64() / covered as f64;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn empty() -> Journal {
        Journal { schema: 1, size: 100, identity: "v1".into(), alt_validators: vec![], created_ns: 1,
                  ranges: vec![], path: PathBuf::new(), version: FileVersion::default() }
    }
    #[test]
    fn coverage_not_sparse_length_proves_completion() {
        let mut j = empty();
        j.record(0, 51).unwrap();
        assert_eq!(j.completed(), 51);
        assert_eq!(j.pending(1), vec![(51, 99)]);
        j.record(75, 25).unwrap();
        assert_eq!(j.pending(1), vec![(51, 74)]);
        j.record(40, 40).unwrap();
        assert_eq!(j.completed(), 100);
        assert!(j.pending(4).is_empty());
    }
    #[test]
    fn records_merge_with_every_neighbour_they_touch() {
        let mut j = empty();
        j.record(10, 10).unwrap();
        j.record(40, 10).unwrap();
        j.record(70, 10).unwrap();
        j.record(0, 5).unwrap();
        assert_eq!(j.ranges, vec![(0, 5), (10, 20), (40, 50), (70, 80)]);
        j.record(20, 20).unwrap(); // touches both 10..20 and 40..50
        assert_eq!(j.ranges, vec![(0, 5), (10, 50), (70, 80)]);
        j.record(3, 90).unwrap(); // swallows everything after 0..5
        assert_eq!(j.ranges, vec![(0, 93)]);
        j.record(50, 5).unwrap(); // already covered
        assert_eq!(j.ranges, vec![(0, 93)]);
    }
    #[test]
    fn flush_waits_for_enough_bytes_or_time() {
        let now = Instant::now();
        let mut budget = FlushBudget::new(1024 * 1024 * 1024, now); // sync every 64 MiB
        budget.wrote(10 * 1024 * 1024);
        assert!(!budget.due(now, u64::MAX, 1.0));
        assert!(budget.due(now + SYNC_EVERY, u64::MAX, 1.0));
        budget.wrote(60 * 1024 * 1024);
        assert!(budget.due(now, u64::MAX, 1.0));
        assert_eq!(budget.started(now), 70 * 1024 * 1024);
        assert!(!budget.due(now + SYNC_EVERY, u64::MAX, 1.0), "nothing new to flush");
    }
    #[test]
    fn flush_is_skipped_when_it_would_outlast_the_hold_room() {
        let now = Instant::now();
        let mut budget = FlushBudget::new(16 * 1024 * 1024, now); // sync every 1 MiB
        budget.wrote(64 * 1024 * 1024);
        // Measured: 1 s per 64 MiB. 1 MiB of room at 100 MiB/s lasts 10 ms.
        budget.finished(64 * 1024 * 1024, Duration::from_secs(1));
        assert!(!budget.due(now, 1024 * 1024, 100.0 * 1024.0 * 1024.0));
        assert!(budget.due(now, 256 * 1024 * 1024, 100.0 * 1024.0 * 1024.0));
    }
    #[test]
    fn bounds_are_enforced() {
        assert!(empty().record(90, 11).is_err());
        assert!(empty().record(u64::MAX, 10).is_err());
    }
}

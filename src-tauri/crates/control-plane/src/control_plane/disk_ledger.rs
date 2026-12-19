//! Concurrent free-space reservation ledger keyed by canonical volume root.
//!
//! When multiple downloads start together (queues, playlists, Link Grabber
//! batches), each one querying raw `volume_free_bytes()` sees the same unspent
//! space and collectively over-commits the drive. Every active task reserves
//! `max(0, total_bytes - written_bytes)` against its destination volume so
//! subsequent preflight checks account for space already promised to siblings.

use crate::control_plane::win_fs;
use std::collections::HashMap;
use std::path::Path;
use std::sync::Mutex;

/// Safety margin kept free beyond promised download bytes (128 MiB).
pub const SAFETY_MARGIN_BYTES: u64 = 128 * 1024 * 1024;

#[derive(Debug, Clone, PartialEq, Eq)]
struct Entry {
    volume_key: String,
    remaining_bytes: u64,
}

/// Point-in-time space view for a destination path.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DiskSnapshot {
    pub free_bytes: u64,
    pub reserved_bytes: u64,
    /// Bytes actually available for a new download (`free - reserved - margin`).
    pub usable_bytes: u64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct DiskSpaceError {
    pub needed_bytes: u64,
    pub free_bytes: u64,
    pub reserved_bytes: u64,
    pub margin_bytes: u64,
}

impl std::fmt::Display for DiskSpaceError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(
            f,
            "not enough free space: need {} bytes (+{} margin), {} free ({} reserved by active downloads)",
            self.needed_bytes, self.margin_bytes, self.free_bytes, self.reserved_bytes
        )
    }
}

/// Thread-safe reservation map shared across the control plane.
#[derive(Default)]
pub struct DiskLedger {
    entries: Mutex<HashMap<String, Entry>>,
    margin_bytes: u64,
}

impl DiskLedger {
    pub fn new(margin_bytes: u64) -> Self {
        Self {
            entries: Mutex::new(HashMap::new()),
            margin_bytes,
        }
    }

    pub fn with_default_margin() -> Self {
        Self::new(SAFETY_MARGIN_BYTES)
    }

    /// Snapshot free, reserved (excluding `exclude_task_id`), and usable bytes
    /// on the volume containing `dest_path`.
    pub fn snapshot(&self, dest_path: &Path, exclude_task_id: Option<&str>) -> Option<DiskSnapshot> {
        let free_bytes = win_fs::volume_free_bytes(dest_path)?;
        let key = win_fs::volume_root_key(dest_path);
        let reserved_bytes = self.reserved_for_key(&key, exclude_task_id);
        let usable_bytes = free_bytes
            .saturating_sub(reserved_bytes)
            .saturating_sub(self.margin_bytes);
        Some(DiskSnapshot {
            free_bytes,
            reserved_bytes,
            usable_bytes,
        })
    }

    /// Total bytes currently reserved on the volume containing `dest_path`.
    pub fn reserved_bytes(&self, dest_path: &Path, exclude_task_id: Option<&str>) -> u64 {
        let key = win_fs::volume_root_key(dest_path);
        self.reserved_for_key(&key, exclude_task_id)
    }

    /// Reserve remaining bytes for `task_id` on `dest_path`'s volume against a
    /// live `volume_free_bytes()` query. Unknown-size downloads (`total_bytes == None`)
    /// reserve `0` bytes so they never block known-size siblings.
    pub fn reserve(
        &self,
        task_id: &str,
        dest_path: &Path,
        total_bytes: Option<u64>,
        written_bytes: u64,
    ) -> Result<DiskSnapshot, DiskSpaceError> {
        let free_bytes = win_fs::volume_free_bytes(dest_path).unwrap_or(u64::MAX);
        self.reserve_with_free(task_id, &win_fs::volume_root_key(dest_path), free_bytes, total_bytes, written_bytes)
    }

    /// Deterministic core used by both `reserve()` and unit tests.
    pub fn reserve_with_free(
        &self,
        task_id: &str,
        volume_key: &str,
        free_bytes: u64,
        total_bytes: Option<u64>,
        written_bytes: u64,
    ) -> Result<DiskSnapshot, DiskSpaceError> {
        let remaining = total_bytes
            .map(|t| t.saturating_sub(written_bytes))
            .unwrap_or(0);
        let mut map = self.entries.lock().unwrap_or_else(|p| p.into_inner());
        let other_reserved: u64 = map
            .iter()
            .filter(|(id, e)| id.as_str() != task_id && e.volume_key == volume_key)
            .map(|(_, e)| e.remaining_bytes)
            .fold(0u64, u64::saturating_add);
        let required_total = remaining
            .saturating_add(other_reserved)
            .saturating_add(if remaining > 0 { self.margin_bytes } else { 0 });
        if remaining > 0 && free_bytes < required_total {
            return Err(DiskSpaceError {
                needed_bytes: remaining,
                free_bytes,
                reserved_bytes: other_reserved,
                margin_bytes: self.margin_bytes,
            });
        }
        if remaining > 0 {
            map.insert(
                task_id.to_string(),
                Entry {
                    volume_key: volume_key.to_string(),
                    remaining_bytes: remaining,
                },
            );
        } else {
            map.remove(task_id);
        }
        let total_reserved = other_reserved.saturating_add(remaining);
        Ok(DiskSnapshot {
            free_bytes,
            reserved_bytes: total_reserved,
            usable_bytes: free_bytes
                .saturating_sub(total_reserved)
                .saturating_sub(self.margin_bytes),
        })
    }

    /// Shrink an active reservation as bytes land on disk.
    pub fn update_written(&self, task_id: &str, total_bytes: u64, written_bytes: u64) {
        let mut map = self.entries.lock().unwrap_or_else(|p| p.into_inner());
        let rem = total_bytes.saturating_sub(written_bytes);
        if rem == 0 {
            map.remove(task_id);
        } else if let Some(entry) = map.get_mut(task_id) {
            entry.remaining_bytes = rem;
        }
    }

    /// Release a task's reservation (called on complete/pause/cancel/fail).
    pub fn release(&self, task_id: &str) {
        let mut map = self.entries.lock().unwrap_or_else(|p| p.into_inner());
        map.remove(task_id);
    }

    /// Clear every reservation (used during startup recovery or clear-on-startup).
    pub fn clear(&self) {
        let mut map = self.entries.lock().unwrap_or_else(|p| p.into_inner());
        map.clear();
    }

    fn reserved_for_key(&self, volume_key: &str, exclude_task_id: Option<&str>) -> u64 {
        let map = self.entries.lock().unwrap_or_else(|p| p.into_inner());
        map.iter()
            .filter(|(id, e)| Some(id.as_str()) != exclude_task_id && e.volume_key == volume_key)
            .map(|(_, e)| e.remaining_bytes)
            .fold(0u64, u64::saturating_add)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn concurrent_reservations_prevent_overcommit_on_same_volume() {
        let ledger = DiskLedger::new(100);
        // Volume has 1,000 bytes free; task A wants 500 -> ok (500 + 100 <= 1000).
        let snap_a = ledger.reserve_with_free("a", "C:\\", 1_000, Some(500), 0).unwrap();
        assert_eq!(snap_a.reserved_bytes, 500);
        assert_eq!(snap_a.usable_bytes, 400);

        // Task B wants 500 -> rejected (500 + 500 + 100 > 1000).
        let err = ledger.reserve_with_free("b", "C:\\", 1_000, Some(500), 0).unwrap_err();
        assert_eq!(err.reserved_bytes, 500);
        assert_eq!(err.needed_bytes, 500);
        assert!(err.to_string().contains("reserved by active downloads"));

        // Task C on a different volume D:\ succeeds independently.
        let snap_c = ledger.reserve_with_free("c", "D:\\", 1_000, Some(800), 0).unwrap();
        assert_eq!(snap_c.reserved_bytes, 800);

        // As task A writes 250 bytes, task B can now fit? (250 + 500 + 100 = 850 <= 1000).
        ledger.update_written("a", 500, 250);
        let snap_b = ledger.reserve_with_free("b", "C:\\", 1_000, Some(500), 0).unwrap();
        assert_eq!(snap_b.reserved_bytes, 750);

        // Releasing A frees its reservation cleanly.
        ledger.release("a");
        assert_eq!(ledger.reserved_for_key("C:\\", None), 500);
    }

    #[test]
    fn unknown_size_does_not_block_or_reserve() {
        let ledger = DiskLedger::new(100);
        let snap = ledger.reserve_with_free("stream", "C:\\", 50, None, 0).unwrap();
        assert_eq!(snap.reserved_bytes, 0);
        assert_eq!(ledger.reserved_for_key("C:\\", None), 0);
    }

    #[test]
    fn re_reserving_same_task_excludes_its_previous_entry() {
        let ledger = DiskLedger::new(100);
        ledger.reserve_with_free("a", "C:\\", 1_000, Some(600), 0).unwrap();
        // Resuming task A with 200 already written should not double-count 600 + 400.
        let snap = ledger.reserve_with_free("a", "C:\\", 1_000, Some(600), 200).unwrap();
        assert_eq!(snap.reserved_bytes, 400);
    }
}

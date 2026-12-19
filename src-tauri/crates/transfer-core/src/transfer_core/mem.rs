//! Process memory awareness and idle allocator reclamation for `transfer-core`.
//!
//! `transfer-core` uses `mimalloc` for fast multi-range buffer allocation, which
//! can retain freed 4–32 MiB arenas in commit charge after a large transfer burst.
//! Calling [`collect_idle`] once all active tasks finish returns freed pages to
//! the OS without changing hot-path download throughput.

use std::sync::OnceLock;

const MIB: u64 = 1024 * 1024;
const GIB: u64 = 1024 * MIB;

/// RAM-scaled write-queue and recycled-buffer limits for `writer`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct BufferBudget {
    pub hold_max: u64,
    pub download_hold_max: u64,
    pub spare_max: usize,
}

impl BufferBudget {
    pub fn for_total_ram(total_bytes: Option<u64>) -> Self {
        match total_bytes {
            Some(bytes) if bytes <= 8 * GIB => Self {
                hold_max: 64 * MIB,
                download_hold_max: 32 * MIB,
                spare_max: 6,
            },
            Some(bytes) if bytes > 16 * GIB => Self {
                hold_max: 256 * MIB,
                download_hold_max: 128 * MIB,
                spare_max: 24,
            },
            _ => Self {
                hold_max: 128 * MIB,
                download_hold_max: 64 * MIB,
                spare_max: 12,
            },
        }
    }
}

/// Cached startup budget so every download checks the same ceilings.
pub fn buffer_budget() -> BufferBudget {
    static BUDGET: OnceLock<BufferBudget> = OnceLock::new();
    *BUDGET.get_or_init(|| BufferBudget::for_total_ram(total_ram_bytes()))
}

#[cfg(windows)]
pub fn total_ram_bytes() -> Option<u64> {
    use windows_sys::Win32::System::SystemInformation::{GlobalMemoryStatusEx, MEMORYSTATUSEX};
    let mut status = MEMORYSTATUSEX::default();
    status.dwLength = std::mem::size_of::<MEMORYSTATUSEX>() as u32;
    let ok = unsafe { GlobalMemoryStatusEx(&mut status) };
    (ok != 0 && status.ullTotalPhys > 0).then_some(status.ullTotalPhys)
}

#[cfg(target_os = "linux")]
pub fn total_ram_bytes() -> Option<u64> {
    let text = std::fs::read_to_string("/proc/meminfo").ok()?;
    for line in text.lines() {
        if let Some(rest) = line.strip_prefix("MemTotal:") {
            let kb: u64 = rest.split_whitespace().next()?.parse().ok()?;
            return Some(kb.saturating_mul(1024));
        }
    }
    None
}

#[cfg(not(any(windows, target_os = "linux")))]
pub fn total_ram_bytes() -> Option<u64> {
    None
}

extern "C" {
    fn mi_collect(force: bool);
}

/// Return freed `mimalloc` segments/pages to the OS once the process goes idle.
pub fn collect_idle() {
    unsafe {
        mi_collect(true);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn buffer_budget_scales_with_system_ram() {
        let low = BufferBudget::for_total_ram(Some(8 * GIB));
        assert_eq!(low.hold_max, 64 * MIB);
        assert_eq!(low.download_hold_max, 32 * MIB);
        assert_eq!(low.spare_max, 6);

        let mid = BufferBudget::for_total_ram(Some(16 * GIB));
        assert_eq!(mid.hold_max, 128 * MIB);
        assert_eq!(mid.download_hold_max, 64 * MIB);
        assert_eq!(mid.spare_max, 12);

        assert_eq!(BufferBudget::for_total_ram(None), mid);

        let high = BufferBudget::for_total_ram(Some(32 * GIB));
        assert_eq!(high.hold_max, 256 * MIB);
        assert_eq!(high.download_hold_max, 128 * MIB);
        assert_eq!(high.spare_max, 24);
    }

    #[test]
    fn total_ram_is_plausible_on_host() {
        if let Some(bytes) = total_ram_bytes() {
            assert!(bytes >= 512 * MIB, "unexpectedly small RAM: {bytes}");
        }
    }
}

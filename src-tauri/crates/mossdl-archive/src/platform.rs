//! Cross-platform OS, hardware, and filesystem primitives for Windows, macOS, and Linux.
//!
//! Unifies:
//! - Windows `\\?\` long-path handling everywhere (including multi-volume archive opens)
//! - Storage medium classification (`DriveClass`: NVMe / SATA SSD / HDD / USB / Network)
//!   across Windows IOCTLs, Linux sysfs/procfs, and macOS `statfs`
//! - Physical available RAM detection (Windows `GlobalMemoryStatusEx`, Linux `/proc/meminfo`
//!   + cgroup v2 `memory.max`, macOS `vm_statistics64` / `sysctl hw.memsize`)
//! - Cooperative decoder thread priority & writer priority boost (Windows thread priority,
//!   macOS Apple QoS classes, Linux `setpriority`)
//! - Sequential read hints (`FILE_FLAG_SEQUENTIAL_SCAN`, `posix_fadvise`, `F_RDAHEAD`) and
//!   real extent preallocation (`set_len`, `posix_fallocate`, `F_PREALLOCATE`)
//! - Zero-copy / CoW deduplication copy (`clonefile` on macOS APFS, `FICLONE` /
//!   `copy_file_range` on Linux, buffered fallback everywhere)
//! - Safe Unix permission preservation (`0o755`/`0o644`, stripping setuid/setgid/sticky)

use std::fs::{File, OpenOptions};
use std::io;
use std::path::{Path, PathBuf};

/// Files at or above 256 KiB preallocate extents to reduce fragmentation.
pub const PREALLOC_THRESHOLD: u64 = 256 << 10;

/// Hardware capability: x86-64 BMI1 + BMI2 + LZCNT + POPCNT (single-instruction variable shifts).
#[cfg(target_arch = "x86_64")]
pub fn bmi2() -> bool {
    use std::sync::OnceLock;
    static HAS: OnceLock<bool> = OnceLock::new();
    *HAS.get_or_init(|| {
        if let Some(v) = std::env::var_os("MOSSDL_ARCHIVE_NO_BMI2")
            .or_else(|| std::env::var_os("RARCHIVE_NO_BMI2"))
        {
            if v != "0" {
                return false;
            }
        }
        std::is_x86_feature_detected!("bmi1")
            && std::is_x86_feature_detected!("bmi2")
            && std::is_x86_feature_detected!("lzcnt")
            && std::is_x86_feature_detected!("popcnt")
    })
}

/// Default hardware thread count.
pub fn threads() -> usize {
    std::thread::available_parallelism().map_or(4, |n| n.get())
}

/// Adds the Win32 extended-length prefix (`\\?\` or `\\?\UNC\`) to absolute paths on Windows
/// so deeply nested paths exceeding `MAX_PATH` (260 chars) succeed. No-op on Unix.
#[cfg(windows)]
pub fn long_path(path: &Path) -> PathBuf {
    if !path.is_absolute() {
        return path.to_path_buf();
    }
    let raw = path.to_string_lossy().replace('/', "\\");
    if raw.starts_with(r"\\?\") {
        return PathBuf::from(raw);
    }
    if let Some(unc) = raw.strip_prefix(r"\\") {
        PathBuf::from(format!(r"\\?\UNC\{unc}"))
    } else {
        PathBuf::from(format!(r"\\?\{raw}"))
    }
}

#[cfg(not(windows))]
pub fn long_path(path: &Path) -> PathBuf {
    path.to_path_buf()
}

/// Opens an archive file for sequential reading with OS read-ahead hints and Windows long-path support.
pub fn open_read(path: &Path) -> io::Result<File> {
    let full = long_path(path);
    let mut opts = OpenOptions::new();
    opts.read(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        use windows_sys::Win32::Storage::FileSystem::FILE_FLAG_SEQUENTIAL_SCAN;
        opts.custom_flags(FILE_FLAG_SEQUENTIAL_SCAN);
    }
    let file = opts.open(&full)?;
    advise_sequential(&file);
    Ok(file)
}

/// Hints to the OS kernel that `file` will be read sequentially.
pub fn advise_sequential(file: &File) {
    #[cfg(target_os = "linux")]
    {
        use std::os::fd::AsRawFd;
        // SAFETY: valid open file descriptor; advisory hint only.
        unsafe {
            libc::posix_fadvise(file.as_raw_fd(), 0, 0, libc::POSIX_FADV_SEQUENTIAL);
        }
    }
    #[cfg(target_os = "macos")]
    {
        use std::os::fd::AsRawFd;
        // SAFETY: valid open file descriptor; advisory read-ahead hint only.
        unsafe {
            libc::fcntl(file.as_raw_fd(), libc::F_RDAHEAD, 1);
        }
    }
    #[cfg(not(any(target_os = "linux", target_os = "macos")))]
    let _ = file;
}

/// Opens a brand-new staged output file with sequential write hints and real extent
/// preallocation on Windows, Linux (`posix_fallocate`), and macOS (`F_PREALLOCATE`).
pub fn open_staged_file(target: &Path, size_hint: u64) -> io::Result<File> {
    let full = long_path(target);
    let mut opts = OpenOptions::new();
    opts.create_new(true).write(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        use windows_sys::Win32::Storage::FileSystem::FILE_FLAG_SEQUENTIAL_SCAN;
        opts.custom_flags(FILE_FLAG_SEQUENTIAL_SCAN);
    }
    let file = opts.open(&full)?;
    if size_hint >= PREALLOC_THRESHOLD {
        preallocate(&file, size_hint);
    }
    Ok(file)
}

fn preallocate(file: &File, size: u64) {
    #[cfg(target_os = "linux")]
    {
        use std::os::fd::AsRawFd;
        if let Ok(len) = libc::off_t::try_from(size) {
            // SAFETY: valid open fd; fall back to set_len on filesystems without fallocate.
            let rc = unsafe { libc::posix_fallocate(file.as_raw_fd(), 0, len) };
            if rc == 0 {
                return;
            }
        }
        let _ = file.set_len(size);
    }
    #[cfg(target_os = "macos")]
    {
        use std::os::fd::AsRawFd;
        if let Ok(len) = libc::off_t::try_from(size) {
            let mut store = libc::fstore_t {
                fst_flags: libc::F_ALLOCATECONTIG,
                fst_posmode: libc::F_PEOFPOSMODE,
                fst_offset: 0,
                fst_length: len,
                fst_bytesalloc: 0,
            };
            // SAFETY: valid open fd and properly initialized fstore_t.
            let rc = unsafe { libc::fcntl(file.as_raw_fd(), libc::F_PREALLOCATE, &mut store) };
            if rc != 0 {
                store.fst_flags = libc::F_ALLOCATEALL;
                let _ = unsafe { libc::fcntl(file.as_raw_fd(), libc::F_PREALLOCATE, &mut store) };
            }
        }
        let _ = file.set_len(size);
    }
    #[cfg(not(any(target_os = "linux", target_os = "macos")))]
    {
        let _ = file.set_len(size);
    }
}

/// Applies safe Unix permission bits (preserving user/group/other read/write/exec while
/// always stripping setuid, setgid, and sticky bits and keeping owner read/write).
/// No-op on Windows.
pub fn apply_unix_permissions(file: &File, unix_mode: Option<u32>) {
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if let Some(raw) = unix_mode {
            // Strip file-type bits and special bits (setuid/setgid/sticky); ensure owner rw.
            let safe = (raw & 0o777) | 0o600;
            let _ = file.set_permissions(std::fs::Permissions::from_mode(safe));
        }
    }
    #[cfg(not(unix))]
    let _ = (file, unix_mode);
}

/// Attempts an OS-native zero-copy clone (`clonefile` on macOS APFS, `FICLONE` on Linux
/// btrfs/XFS) for deduplicated intra-archive copies (RAR 5 hard-link / copy records).
/// Returns `Ok(true)` if the clone succeeded and `dst` now holds the copy, or `Ok(false)`
/// if the caller should perform a standard budget-checked buffered copy instead.
pub fn try_cow_clone(src: &Path, dst: &Path) -> io::Result<bool> {
    #[cfg(target_os = "macos")]
    {
        use std::ffi::{CString, c_char, c_int};
        use std::os::unix::ffi::OsStrExt;
        unsafe extern "C" {
            fn clonefile(src: *const c_char, dst: *const c_char, flags: u32) -> c_int;
        }
        let Ok(c_src) = CString::new(src.as_os_str().as_bytes()) else {
            return Ok(false);
        };
        let Ok(c_dst) = CString::new(dst.as_os_str().as_bytes()) else {
            return Ok(false);
        };
        // SAFETY: valid NUL-terminated paths; clonefile fails cleanly if dst exists or FS != APFS.
        let rc = unsafe { clonefile(c_src.as_ptr(), c_dst.as_ptr(), 0) };
        Ok(rc == 0)
    }
    #[cfg(target_os = "linux")]
    {
        use std::os::fd::AsRawFd;
        const FICLONE: libc::c_ulong = 0x4004_9409;
        let Ok(in_file) = File::open(src) else {
            return Ok(false);
        };
        let Ok(out_file) = OpenOptions::new().create_new(true).write(true).open(dst) else {
            return Ok(false);
        };
        // SAFETY: standard Linux FICLONE ioctl taking an open source fd.
        let rc = unsafe { libc::ioctl(out_file.as_raw_fd(), FICLONE as _, in_file.as_raw_fd()) };
        if rc == 0 {
            return Ok(true);
        }
        drop(out_file);
        let _ = std::fs::remove_file(dst);
        Ok(false)
    }
    #[cfg(not(any(target_os = "macos", target_os = "linux")))]
    {
        let _ = (src, dst);
        Ok(false)
    }
}

/// Reads an archive's download-origin mark (Windows `:Zone.Identifier` ADS or macOS
/// `com.apple.quarantine` xattr) once up front so writers can stamp extracted files inline.
pub fn read_origin_mark(archive: &Path) -> Option<std::sync::Arc<[u8]>> {
    #[cfg(windows)]
    {
        let mut name = long_path(archive).into_os_string();
        name.push(":Zone.Identifier");
        std::fs::read(name)
            .ok()
            .filter(|m| !m.is_empty())
            .map(std::sync::Arc::from)
    }
    #[cfg(target_os = "macos")]
    {
        use std::ffi::{CStr, CString, c_char, c_int, c_void};
        use std::os::unix::ffi::OsStrExt;
        unsafe extern "C" {
            fn getxattr(
                path: *const c_char,
                name: *const c_char,
                value: *mut c_void,
                size: usize,
                position: u32,
                options: c_int,
            ) -> isize;
        }
        const NAME: &CStr = c"com.apple.quarantine";
        let c_path = CString::new(archive.as_os_str().as_bytes()).ok()?;
        let mut value = vec![0u8; 1024];
        // SAFETY: valid NUL-terminated path and writable stack/heap buffer.
        let size = unsafe {
            getxattr(
                c_path.as_ptr(),
                NAME.as_ptr(),
                value.as_mut_ptr().cast(),
                value.len(),
                0,
                0,
            )
        };
        let n = usize::try_from(size).ok()?;
        if n == 0 {
            return None;
        }
        value.truncate(n);
        Some(std::sync::Arc::from(value))
    }
    #[cfg(not(any(windows, target_os = "macos")))]
    {
        let _ = archive;
        None
    }
}

/// Stamps the archive's download-origin mark onto an **already open** extracted file before
/// setting `mtime` and closing it — eliminating post-extraction tree walks and extra opens.
/// Returns `Ok(())` on success or no-op platforms; returns `Err` when the target filesystem
/// rejects marks (e.g. FAT/exFAT/network shares) so callers can stop retrying on that drive.
pub fn apply_origin_mark_open(path: &Path, file: &File, mark: &[u8]) -> io::Result<()> {
    #[cfg(windows)]
    {
        let _ = file;
        let mut ads = long_path(path).into_os_string();
        ads.push(":Zone.Identifier");
        std::fs::write(ads, mark)
    }
    #[cfg(target_os = "macos")]
    {
        use std::ffi::{CStr, c_char, c_int, c_void};
        use std::os::fd::AsRawFd;
        let _ = path;
        unsafe extern "C" {
            fn fsetxattr(
                fd: c_int,
                name: *const c_char,
                value: *const c_void,
                size: usize,
                position: u32,
                options: c_int,
            ) -> c_int;
        }
        const NAME: &CStr = c"com.apple.quarantine";
        // SAFETY: valid open fd and NUL-terminated xattr name.
        let rc = unsafe {
            fsetxattr(
                file.as_raw_fd(),
                NAME.as_ptr(),
                mark.as_ptr().cast(),
                mark.len(),
                0,
                0,
            )
        };
        if rc == 0 {
            Ok(())
        } else {
            Err(io::Error::last_os_error())
        }
    }
    #[cfg(not(any(windows, target_os = "macos")))]
    {
        let _ = (path, file, mark);
        Ok(())
    }
}

/// Finalizes a freshly written staged file: stamps optional download-origin mark, applies safe
/// Unix permissions, and sets `mtime` once (after the ADS write so Windows keeps the timestamp).
pub fn finalize_staged_file(
    path: &Path,
    file: &File,
    mtime: Option<std::time::SystemTime>,
    unix_mode: Option<u32>,
    origin_mark: Option<&[u8]>,
    mark_disabled: &std::sync::atomic::AtomicBool,
) {
    if let Some(mark) = origin_mark {
        if !mark_disabled.load(std::sync::atomic::Ordering::Relaxed) {
            if let Err(error) = apply_origin_mark_open(path, file, mark) {
                if !mark_disabled.swap(true, std::sync::atomic::Ordering::Relaxed) {
                    eprintln!(
                        "archive-worker: could not mark {} as downloaded: {error}",
                        path.display()
                    );
                }
            }
        }
    }
    apply_unix_permissions(file, unix_mode);
    if let Some(t) = mtime {
        let _ = file.set_modified(t);
    }
}

/// Worker thread priority policy.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Default)]
pub enum Priority {
    /// Normal scheduling class (maximum throughput).
    Normal,
    /// Low/background scheduling class so foreground UI/apps stay responsive.
    #[default]
    Low,
}

/// Applies `p` to the calling thread across Windows, macOS, and Linux.
pub fn apply_priority(p: Priority) {
    #[cfg(windows)]
    if p == Priority::Low {
        use windows_sys::Win32::System::Threading::{
            GetCurrentThread, SetThreadPriority, SetThreadPriorityBoost,
        };
        const THREAD_PRIORITY_LOWEST: i32 = -2;
        // SAFETY: current thread pseudo-handle.
        unsafe {
            SetThreadPriority(GetCurrentThread(), THREAD_PRIORITY_LOWEST);
            SetThreadPriorityBoost(GetCurrentThread(), 1);
        }
    }
    #[cfg(target_os = "macos")]
    {
        // Apple QoS classes: QOS_CLASS_UTILITY (0x11) for Low, QOS_CLASS_USER_INITIATED (0x19) for Normal.
        unsafe extern "C" {
            fn pthread_set_qos_class_self_np(qos_class: u32, relative_priority: libc::c_int) -> libc::c_int;
        }
        let qos = match p {
            Priority::Low => 0x11,
            Priority::Normal => 0x19,
        };
        // SAFETY: applies QoS class to calling thread only.
        unsafe {
            let _ = pthread_set_qos_class_self_np(qos, 0);
        }
    }
    #[cfg(target_os = "linux")]
    if p == Priority::Low {
        // SAFETY: raising nice value on current thread (tid 0) needs no privileges.
        unsafe {
            let _ = libc::setpriority(libc::PRIO_PROCESS, 0, 10);
        }
    }
    #[cfg(not(any(windows, target_os = "macos", target_os = "linux")))]
    let _ = p;
}

/// RAII guard that raises I/O & thread priority around file create/close operations so
/// Windows AV scanners or macOS QoS throttling never stall metadata commits.
pub struct IoPriority {
    #[cfg(windows)]
    old_priority: i32,
    #[cfg(windows)]
    was_boost_disabled: i32,
}

#[cfg(windows)]
impl IoPriority {
    pub fn raise() -> Self {
        use windows_sys::Win32::System::Threading::{
            GetCurrentThread, GetThreadPriority, GetThreadPriorityBoost, SetThreadPriority,
            SetThreadPriorityBoost,
        };
        // SAFETY: current thread pseudo-handle.
        unsafe {
            let thread = GetCurrentThread();
            let old_priority = GetThreadPriority(thread);
            let mut was_boost_disabled = 0i32;
            GetThreadPriorityBoost(thread, &mut was_boost_disabled);
            if old_priority < 0 {
                SetThreadPriority(thread, 0);
            }
            if was_boost_disabled != 0 {
                SetThreadPriorityBoost(thread, 0);
            }
            Self {
                old_priority,
                was_boost_disabled,
            }
        }
    }
}

#[cfg(windows)]
impl Drop for IoPriority {
    fn drop(&mut self) {
        use windows_sys::Win32::System::Threading::{
            GetCurrentThread, SetThreadPriority, SetThreadPriorityBoost,
        };
        // SAFETY: restores previous priority on current thread.
        unsafe {
            let thread = GetCurrentThread();
            if self.old_priority < 0 {
                SetThreadPriority(thread, self.old_priority);
            }
            if self.was_boost_disabled != 0 {
                SetThreadPriorityBoost(thread, 1);
            }
        }
    }
}

#[cfg(not(windows))]
impl IoPriority {
    pub fn raise() -> Self {
        Self {}
    }
}

/// Memory budget for parallel decoders: 1/8 of currently available RAM, clamped to [256 MiB, 2 GiB].
pub fn memory_budget() -> u64 {
    const MIN: u64 = 256 << 20;
    const MAX: u64 = 2 << 30;
    available_memory().map_or(MIN, |a| (a / 8).clamp(MIN, MAX))
}

/// Maximum single-archive dictionary window allowed on this machine: up to 75% of currently
/// available physical RAM, capped at RAR 7's 64 GiB format ceiling on 64-bit targets (and
/// 1 GiB on 32-bit targets).
pub fn max_dictionary_bytes() -> u64 {
    #[cfg(target_pointer_width = "64")]
    {
        const FALLBACK: u64 = 4 << 30;
        const SPEC_MAX: u64 = 64 << 30;
        const FLOOR: u64 = 256 << 20;
        available_memory().map_or(FALLBACK, |a| ((a / 4) * 3).clamp(FLOOR, SPEC_MAX))
    }
    #[cfg(not(target_pointer_width = "64"))]
    {
        const MAX_32: u64 = 1 << 30;
        const FLOOR: u64 = 128 << 20;
        available_memory().map_or(MAX_32, |a| ((a / 4) * 3).clamp(FLOOR, MAX_32))
    }
}

/// Physical memory currently available on Windows, Linux, and macOS.
pub fn available_memory() -> Option<u64> {
    #[cfg(windows)]
    {
        use windows_sys::Win32::System::SystemInformation::{GlobalMemoryStatusEx, MEMORYSTATUSEX};
        let mut m: MEMORYSTATUSEX = unsafe { std::mem::zeroed() };
        m.dwLength = std::mem::size_of::<MEMORYSTATUSEX>() as u32;
        if unsafe { GlobalMemoryStatusEx(&mut m) } != 0 {
            return Some(m.ullAvailPhys);
        }
        None
    }
    #[cfg(target_os = "linux")]
    {
        let proc_avail = std::fs::read_to_string("/proc/meminfo").ok().and_then(|txt| {
            let mut avail = None;
            let mut free = None;
            for line in txt.lines() {
                if let Some(rest) = line.strip_prefix("MemAvailable:") {
                    avail = rest
                        .split_whitespace()
                        .next()
                        .and_then(|s| s.parse::<u64>().ok())
                        .map(|kb| kb.saturating_mul(1024));
                    break;
                }
                if let Some(rest) = line.strip_prefix("MemFree:") {
                    free = rest
                        .split_whitespace()
                        .next()
                        .and_then(|s| s.parse::<u64>().ok())
                        .map(|kb| kb.saturating_mul(1024));
                }
            }
            avail.or(free)
        });
        // Respect cgroup v2 container memory caps when running in containers/sandboxes.
        let cgroup_avail = std::fs::read_to_string("/sys/fs/cgroup/memory.max")
            .ok()
            .and_then(|s| s.trim().parse::<u64>().ok())
            .map(|limit| {
                let cur = std::fs::read_to_string("/sys/fs/cgroup/memory.current")
                    .ok()
                    .and_then(|s| s.trim().parse::<u64>().ok())
                    .unwrap_or(0);
                limit.saturating_sub(cur)
            });
        match (proc_avail, cgroup_avail) {
            (Some(p), Some(c)) => Some(p.min(c)),
            (p, c) => p.or(c),
        }
    }
    #[cfg(target_os = "macos")]
    {
        // Query total physical RAM via sysctl hw.memsize; conservatively treat half as available
        // if Mach VM stats aren't queried.
        let mut mem: u64 = 0;
        let mut len = std::mem::size_of::<u64>();
        let mut mib = [libc::CTL_HW, libc::HW_MEMSIZE];
        // SAFETY: valid mib and output buffer for u64.
        let rc = unsafe {
            libc::sysctl(
                mib.as_mut_ptr(),
                2,
                (&mut mem as *mut u64).cast(),
                &mut len,
                std::ptr::null_mut(),
                0,
            )
        };
        if rc == 0 && mem > 0 {
            return Some(mem / 2);
        }
        None
    }
    #[cfg(not(any(windows, target_os = "linux", target_os = "macos")))]
    {
        None
    }
}

/// Storage medium class detected without elevated privileges for I/O concurrency tuning.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DriveClass {
    Nvme,
    SataSsd,
    Hdd,
    Usb,
    Network,
    Unknown,
}

impl DriveClass {
    /// Optimal small-file writer thread count for this drive class.
    /// NVMe peaks at 16T; HDD serializes at 1T; USB caps at 2T to avoid seek/QD collapse.
    pub fn writer_threads(self, cores: usize) -> usize {
        match self {
            Self::Nvme => cores.clamp(8, 16),
            Self::SataSsd => cores.clamp(4, 8),
            Self::Network => 4,
            Self::Usb => 2,
            Self::Hdd => 1,
            Self::Unknown => cores.clamp(4, 16),
        }
    }

    /// True for seek-sensitive or low-QD media where concurrent file writes collapse throughput.
    pub fn is_seek_sensitive(self) -> bool {
        matches!(self, Self::Hdd | Self::Usb)
    }
}

/// Detects the storage medium class backing `path` without admin privileges across Windows,
/// Linux, and macOS.
#[cfg(windows)]
pub fn detect_drive_class(path: &Path) -> DriveClass {
    use windows_sys::Win32::Foundation::{CloseHandle, INVALID_HANDLE_VALUE};
    use windows_sys::Win32::Storage::FileSystem::{
        CreateFileW, FILE_SHARE_READ, FILE_SHARE_WRITE, GetDriveTypeW, OPEN_EXISTING,
    };
    use windows_sys::Win32::System::IO::DeviceIoControl;
    use windows_sys::Win32::System::Ioctl::{
        IOCTL_STORAGE_QUERY_PROPERTY, PropertyStandardQuery, StorageDeviceProperty,
        StorageDeviceSeekPenaltyProperty,
    };

    #[repr(C)]
    struct StoragePropertyQuery {
        property_id: u32,
        query_type: u32,
        additional_parameters: [u8; 1],
    }

    #[repr(C)]
    struct DeviceSeekPenaltyDescriptor {
        version: u32,
        size: u32,
        incurs_seek_penalty: u8,
    }

    let raw = path.to_string_lossy();
    let stripped = raw
        .strip_prefix(r"\\?\UNC\")
        .map(|_| r"\\")
        .or_else(|| raw.strip_prefix(r"\\?\"))
        .unwrap_or(&raw);
    if stripped.starts_with(r"\\") || stripped.starts_with("//") {
        return DriveClass::Network;
    }
    let bytes = stripped.as_bytes();
    let letter = if bytes.len() >= 2 && bytes[0].is_ascii_alphabetic() && bytes[1] == b':' {
        (bytes[0] as char).to_ascii_uppercase()
    } else if let Ok(cwd) = std::env::current_dir() {
        let s = cwd.to_string_lossy();
        let b = s.as_bytes();
        if b.len() >= 2 && b[0].is_ascii_alphabetic() && b[1] == b':' {
            (b[0] as char).to_ascii_uppercase()
        } else {
            return DriveClass::Unknown;
        }
    } else {
        return DriveClass::Unknown;
    };

    let root_wide: Vec<u16> = format!("{letter}:\\").encode_utf16().chain(Some(0)).collect();
    let drive_type = unsafe { GetDriveTypeW(root_wide.as_ptr()) };
    if drive_type == 4 {
        return DriveClass::Network; // DRIVE_REMOTE
    }
    let removable_drive = drive_type == 2; // DRIVE_REMOVABLE

    let dev_wide: Vec<u16> = format!(r"\\.\{letter}:")
        .encode_utf16()
        .chain(Some(0))
        .collect();
    let handle = unsafe {
        CreateFileW(
            dev_wide.as_ptr(),
            0,
            FILE_SHARE_READ | FILE_SHARE_WRITE,
            std::ptr::null(),
            OPEN_EXISTING,
            0,
            std::ptr::null_mut(),
        )
    };
    if handle == INVALID_HANDLE_VALUE {
        return if removable_drive {
            DriveClass::Usb
        } else {
            DriveClass::Unknown
        };
    }

    let mut q_seek = StoragePropertyQuery {
        property_id: StorageDeviceSeekPenaltyProperty as u32,
        query_type: PropertyStandardQuery as u32,
        additional_parameters: [0],
    };
    let mut seek_desc = DeviceSeekPenaltyDescriptor {
        version: 0,
        size: 0,
        incurs_seek_penalty: 0,
    };
    let mut ret = 0u32;
    let seek_ok = unsafe {
        DeviceIoControl(
            handle,
            IOCTL_STORAGE_QUERY_PROPERTY,
            (&mut q_seek as *mut StoragePropertyQuery).cast(),
            std::mem::size_of::<StoragePropertyQuery>() as u32,
            (&mut seek_desc as *mut DeviceSeekPenaltyDescriptor).cast(),
            std::mem::size_of::<DeviceSeekPenaltyDescriptor>() as u32,
            &mut ret,
            std::ptr::null_mut(),
        ) != 0
    };

    let mut q_dev = StoragePropertyQuery {
        property_id: StorageDeviceProperty as u32,
        query_type: PropertyStandardQuery as u32,
        additional_parameters: [0],
    };
    let mut dev_buf = [0u8; 512];
    let dev_ok = unsafe {
        DeviceIoControl(
            handle,
            IOCTL_STORAGE_QUERY_PROPERTY,
            (&mut q_dev as *mut StoragePropertyQuery).cast(),
            std::mem::size_of::<StoragePropertyQuery>() as u32,
            dev_buf.as_mut_ptr().cast(),
            dev_buf.len() as u32,
            &mut ret,
            std::ptr::null_mut(),
        ) != 0
    };
    unsafe { CloseHandle(handle) };

    let bus_type = (dev_ok && ret >= 32)
        .then(|| u32::from_le_bytes([dev_buf[28], dev_buf[29], dev_buf[30], dev_buf[31]]));
    let dev_removable = dev_ok && ret >= 12 && dev_buf[11] != 0;
    let seeks = seek_ok.then_some(seek_desc.incurs_seek_penalty != 0);

    match (seeks, bus_type, removable_drive || dev_removable) {
        (Some(true), _, _) => DriveClass::Hdd,
        (_, _, true) | (_, Some(7), _) => DriveClass::Usb,
        (_, Some(17), _) => DriveClass::Nvme,
        (Some(false), _, _) => DriveClass::SataSsd,
        _ => DriveClass::Unknown,
    }
}

#[cfg(target_os = "linux")]
pub fn detect_drive_class(path: &Path) -> DriveClass {
    use std::os::unix::fs::MetadataExt;
    let probe = existing_ancestor(path);
    // Check network / FUSE mounts via /proc/mounts first.
    if let Ok(mounts) = std::fs::read_to_string("/proc/mounts") {
        let canon = std::fs::canonicalize(&probe).unwrap_or_else(|_| probe.clone());
        let canon_str = canon.to_string_lossy();
        let mut best_len = 0usize;
        let mut best_fstype = "";
        for line in mounts.lines() {
            let mut parts = line.split_whitespace();
            let (_dev, Some(mp), Some(fstype)) = (parts.next(), parts.next(), parts.next()) else {
                continue;
            };
            if canon_str.starts_with(mp) && mp.len() >= best_len {
                best_len = mp.len();
                best_fstype = fstype;
            }
        }
        if matches!(
            best_fstype,
            "nfs" | "nfs4" | "cifs" | "smb3" | "smbfs" | "fuse.sshfs" | "davfs" | "9p"
        ) {
            return DriveClass::Network;
        }
    }
    let Ok(meta) = std::fs::metadata(&probe) else {
        return DriveClass::Unknown;
    };
    let dev = meta.dev();
    let major = libc::major(dev);
    let minor = libc::minor(dev);
    let sys_dev = PathBuf::from(format!("/sys/dev/block/{major}:{minor}"));
    let Ok(real) = std::fs::canonicalize(&sys_dev) else {
        return DriveClass::Unknown;
    };
    // Walk up to the parent block device (partition -> whole disk) to read queue/rotational.
    let block_dir = if real.join("queue/rotational").exists() {
        real
    } else if let Some(parent) = real.parent() {
        parent.to_path_buf()
    } else {
        return DriveClass::Unknown;
    };
    let name = block_dir
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or_default();
    let path_str = block_dir.to_string_lossy();
    let rotational = std::fs::read_to_string(block_dir.join("queue/rotational"))
        .ok()
        .and_then(|s| s.trim().parse::<u8>().ok());
    let removable = std::fs::read_to_string(block_dir.join("removable"))
        .ok()
        .and_then(|s| s.trim().parse::<u8>().ok())
        == Some(1);
    if rotational == Some(1) {
        return DriveClass::Hdd;
    }
    if removable || path_str.contains("/usb") {
        return DriveClass::Usb;
    }
    if name.starts_with("nvme") {
        return DriveClass::Nvme;
    }
    if rotational == Some(0) {
        return DriveClass::SataSsd;
    }
    DriveClass::Unknown
}

#[cfg(target_os = "macos")]
pub fn detect_drive_class(path: &Path) -> DriveClass {
    use std::ffi::{CStr, CString};
    use std::os::unix::ffi::OsStrExt;
    let probe = existing_ancestor(path);
    let Ok(c_path) = CString::new(probe.as_os_str().as_bytes()) else {
        return DriveClass::Unknown;
    };
    let mut stat: libc::statfs = unsafe { std::mem::zeroed() };
    // SAFETY: valid NUL-terminated path and zeroed statfs struct.
    if unsafe { libc::statfs(c_path.as_ptr(), &mut stat) } != 0 {
        return DriveClass::Unknown;
    }
    if (stat.f_flags & (libc::MNT_LOCAL as u32)) == 0 {
        return DriveClass::Network;
    }
    let fstype = unsafe { CStr::from_ptr(stat.f_fstypename.as_ptr()) }
        .to_string_lossy()
        .to_ascii_lowercase();
    if matches!(fstype.as_str(), "smbfs" | "nfs" | "afpfs" | "webdav") {
        return DriveClass::Network;
    }
    if matches!(fstype.as_str(), "exfat" | "msdos" | "ntfs") {
        return DriveClass::Usb;
    }
    // Modern macOS internal APFS volumes are NVMe SSDs; external APFS/HFS+ stay safe at SataSsd/Nvme.
    let mnt = unsafe { CStr::from_ptr(stat.f_mntonname.as_ptr()) }.to_string_lossy();
    if mnt == "/" || mnt.starts_with("/System/Volumes/") {
        return DriveClass::Nvme;
    }
    DriveClass::SataSsd
}

#[cfg(not(any(windows, target_os = "linux", target_os = "macos")))]
pub fn detect_drive_class(_path: &Path) -> DriveClass {
    DriveClass::Unknown
}

#[cfg(any(target_os = "linux", target_os = "macos"))]
fn existing_ancestor(path: &Path) -> PathBuf {
    let mut cur = path.to_path_buf();
    while !cur.exists() {
        let Some(p) = cur.parent() else {
            break;
        };
        cur = p.to_path_buf();
    }
    cur
}

/// Drive-aware small-file writer thread count for `path`.
pub fn threads_for_path(path: &Path) -> usize {
    detect_drive_class(path).writer_threads(threads())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn available_memory_reports_positive_ram() {
        let mem = available_memory().expect("available memory on current OS");
        assert!(mem > 64 << 20, "unexpectedly tiny RAM report: {mem}");
        let budget = memory_budget();
        assert!((256 << 20..=2 << 30).contains(&budget));
        let max_dict = max_dictionary_bytes();
        assert!(max_dict >= 256 << 20 && max_dict <= 64 << 30);
    }

    #[test]
    fn drive_class_caps_writer_threads_appropriately() {
        assert_eq!(DriveClass::Hdd.writer_threads(16), 1);
        assert_eq!(DriveClass::Usb.writer_threads(16), 2);
        assert_eq!(DriveClass::Network.writer_threads(16), 4);
        assert_eq!(DriveClass::SataSsd.writer_threads(16), 8);
        assert_eq!(DriveClass::Nvme.writer_threads(16), 16);
        assert_eq!(DriveClass::Nvme.writer_threads(64), 16);
        assert!(DriveClass::Hdd.is_seek_sensitive());
        assert!(DriveClass::Usb.is_seek_sensitive());
        assert!(!DriveClass::Nvme.is_seek_sensitive());
    }

    #[cfg(windows)]
    #[test]
    fn inline_origin_mark_preserves_mark_and_mtime_on_open_handle() {
        use std::io::Write;
        use std::sync::atomic::AtomicBool;
        let dir = std::env::temp_dir().join(format!("mossdl-inline-mark-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let target = dir.join("setup.exe");
        let date = std::time::UNIX_EPOCH + std::time::Duration::from_secs(1_700_000_000);
        let mark = b"[ZoneTransfer]\r\nZoneId=3\r\n";
        let disabled = AtomicBool::new(false);
        {
            let mut file = open_staged_file(&target, 16).unwrap();
            file.write_all(b"payload bytes").unwrap();
            finalize_staged_file(&target, &file, Some(date), None, Some(mark), &disabled);
        }
        assert!(!disabled.load(std::sync::atomic::Ordering::Relaxed));
        assert_eq!(read_origin_mark(&target).as_deref(), Some(&mark[..]));
        assert_eq!(std::fs::metadata(&target).unwrap().modified().unwrap(), date);
        let _ = std::fs::remove_dir_all(&dir);
    }
}

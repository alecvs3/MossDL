//! Parallel small-file writer pool with Windows I/O priority boost guard.
//!
//! For archives containing thousands of small files, the dominant cost on Windows is
//! file create/close + antivirus close-handle scanning rather than decompression.
//! `ParWriter` dispatches files up to `SMALL_FILE_THRESHOLD` (4 MiB) across a bounded
//! thread pool (64 MiB queue backpressure, directory creation cache) inside the staging
//! directory while the reader thread keeps decoding.

use std::collections::HashSet;
use std::fs::{self, File, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::mpsc::{sync_channel, Receiver, SyncSender};
use std::sync::{Arc, Condvar, Mutex};
use std::time::SystemTime;

use super::sanitize::long_path;

/// Files up to 4 MiB are handed to `ParWriter`; larger files stream directly.
pub const SMALL_FILE_THRESHOLD: u64 = 4 << 20;

/// Files at or above 256 KiB are preallocated via `set_len` to reduce NTFS fragmentation.
pub const PREALLOC_THRESHOLD: u64 = 256 << 10;

/// Maximum queued payload bytes before `submit()` blocks for backpressure.
const QUEUE_BUDGET: u64 = 64 << 20;

/// Storage medium class detected without admin privileges for I/O concurrency tuning.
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
    /// Benchmarks on NVMe show 16T peaks at ~9,900 files/s while 32T regresses on NTFS MFT lock contention.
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

    /// True for seek-sensitive or low-QD media where concurrent file writes cause throughput collapse.
    pub fn is_seek_sensitive(self) -> bool {
        matches!(self, Self::Hdd | Self::Usb)
    }
}

/// Detects the storage medium class backing `path` without elevated privileges.
#[cfg(windows)]
pub fn detect_drive_class(path: &Path) -> DriveClass {
    use windows_sys::Win32::Foundation::{CloseHandle, INVALID_HANDLE_VALUE};
    use windows_sys::Win32::Storage::FileSystem::{
        CreateFileW, GetDriveTypeW, FILE_SHARE_READ, FILE_SHARE_WRITE, OPEN_EXISTING,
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
            &mut q_seek as *mut _ as *mut _,
            std::mem::size_of::<StoragePropertyQuery>() as u32,
            &mut seek_desc as *mut _ as *mut _,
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
            &mut q_dev as *mut _ as *mut _,
            std::mem::size_of::<StoragePropertyQuery>() as u32,
            dev_buf.as_mut_ptr() as *mut _,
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

#[cfg(not(windows))]
pub fn detect_drive_class(_path: &Path) -> DriveClass {
    DriveClass::Unknown
}

/// Drive-aware small-file writer thread count for `path`.
pub fn threads_for_path(path: &Path) -> usize {
    let cores = std::thread::available_parallelism().map_or(4, |n| n.get());
    detect_drive_class(path).writer_threads(cores)
}

/// Default writer thread count when no target path is available.
#[allow(dead_code)]
pub fn default_threads() -> usize {
    let cores = std::thread::available_parallelism().map_or(4, |n| n.get());
    cores.clamp(4, 16)
}

/// Opens a brand-new staged file with `FILE_FLAG_SEQUENTIAL_SCAN` on Windows and
/// preallocates extents via `set_len(size_hint)` when `size_hint >= PREALLOC_THRESHOLD`.
pub fn open_staged_file(target: &Path, size_hint: u64) -> std::io::Result<File> {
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
        let _ = file.set_len(size_hint);
    }
    Ok(file)
}

/// RAII guard that temporarily ensures normal thread priority and Windows wake-up priority
/// boost around file create/close operations so AV close-handle waits don't starve.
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

struct WriteJob {
    target: PathBuf,
    data: Vec<u8>,
    mtime: Option<SystemTime>,
}

struct Shared {
    files: AtomicU64,
    bytes: AtomicU64,
    error: Mutex<Option<String>>,
    failed: AtomicBool,
    stop: AtomicBool,
    cancel: Arc<AtomicBool>,
    queued: Mutex<u64>,
    room: Condvar,
    made_dirs: Mutex<HashSet<PathBuf>>,
}

/// Parallel writer pool targeting files inside a staging directory.
pub struct ParWriter {
    tx: Option<SyncSender<WriteJob>>,
    threads: Vec<std::thread::JoinHandle<()>>,
    shared: Arc<Shared>,
}

fn write_staged_file(
    target: &Path,
    data: &[u8],
    mtime: Option<SystemTime>,
    made_dirs: &Mutex<HashSet<PathBuf>>,
) -> Result<(), String> {
    let _io = IoPriority::raise();
    if let Some(parent) = target.parent() {
        let need_create = {
            let guard = made_dirs.lock().unwrap_or_else(|p| p.into_inner());
            !guard.contains(parent)
        };
        if need_create {
            fs::create_dir_all(long_path(parent))
                .map_err(|e| format!("create staging parent {}: {e}", parent.display()))?;
            made_dirs
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .insert(parent.to_path_buf());
        }
    }
    let mut file = open_staged_file(target, data.len() as u64)
        .map_err(|e| format!("create staged file {}: {e}", target.display()))?;
    let write_res = file
        .write_all(data)
        .map_err(|e| format!("write staged file {}: {e}", target.display()));
    if write_res.is_ok() {
        if let Some(t) = mtime {
            let _ = file.set_modified(t);
        }
    }
    drop(file);
    if let Err(err) = write_res {
        let _ = fs::remove_file(long_path(target));
        return Err(err);
    }
    Ok(())
}

impl ParWriter {
    pub fn new(threads: usize, cancel: Arc<AtomicBool>) -> Self {
        let shared = Arc::new(Shared {
            files: AtomicU64::new(0),
            bytes: AtomicU64::new(0),
            error: Mutex::new(None),
            failed: AtomicBool::new(false),
            stop: AtomicBool::new(false),
            cancel,
            queued: Mutex::new(0),
            room: Condvar::new(),
            made_dirs: Mutex::new(HashSet::new()),
        });
        let (tx, rx) = sync_channel::<WriteJob>(1024);
        let rx = Arc::new(Mutex::new(rx));
        let count = threads.max(1);
        let mut handles = Vec::with_capacity(count);
        for idx in 0..count {
            let rx_clone = rx.clone();
            let sh_clone = shared.clone();
            let handle = std::thread::Builder::new()
                .name(format!("archive-parwrite-{idx}"))
                .spawn(move || worker_loop(&rx_clone, &sh_clone))
                .expect("spawn parwrite worker");
            handles.push(handle);
        }
        Self {
            tx: Some(tx),
            threads: handles,
            shared,
        }
    }

    pub fn check(&self) -> Result<(), String> {
        if self.shared.cancel.load(Ordering::Relaxed) {
            return Err("archive job canceled".into());
        }
        if self.shared.failed.load(Ordering::Relaxed) {
            if let Some(err) = self
                .shared
                .error
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .take()
            {
                return Err(err);
            }
            return Err("parallel staging write failed".into());
        }
        Ok(())
    }

    pub fn submit(
        &self,
        target: PathBuf,
        data: Vec<u8>,
        mtime: Option<SystemTime>,
    ) -> Result<(), String> {
        self.check()?;
        let len = data.len() as u64;
        {
            let mut queued = self.shared.queued.lock().unwrap_or_else(|p| p.into_inner());
            while *queued > 0
                && *queued + len > QUEUE_BUDGET
                && !self.shared.failed.load(Ordering::Relaxed)
                && !self.shared.cancel.load(Ordering::Relaxed)
            {
                queued = self
                    .shared
                    .room
                    .wait(queued)
                    .unwrap_or_else(|p| p.into_inner());
            }
            *queued += len;
        }
        self.check()?;
        if let Some(tx) = &self.tx {
            tx.send(WriteJob {
                target,
                data,
                mtime,
            })
            .map_err(|_| "parallel writer pool stopped".to_string())?;
        }
        Ok(())
    }

    pub fn ensure_dir(&self, dir: &Path) -> Result<(), String> {
        let need_create = {
            let guard = self
                .shared
                .made_dirs
                .lock()
                .unwrap_or_else(|p| p.into_inner());
            !guard.contains(dir)
        };
        if need_create {
            let _io = IoPriority::raise();
            fs::create_dir_all(long_path(dir))
                .map_err(|e| format!("create staging dir {}: {e}", dir.display()))?;
            self.shared
                .made_dirs
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .insert(dir.to_path_buf());
        }
        Ok(())
    }

    pub fn abandon(&self) {
        self.shared.stop.store(true, Ordering::Relaxed);
    }

    pub fn finish(mut self) -> Result<(u64, u64), String> {
        self.tx.take();
        for handle in self.threads.drain(..) {
            let _ = handle.join();
        }
        self.check()?;
        Ok((
            self.shared.files.load(Ordering::Relaxed),
            self.shared.bytes.load(Ordering::Relaxed),
        ))
    }
}

impl Drop for ParWriter {
    fn drop(&mut self) {
        self.shared.stop.store(true, Ordering::Relaxed);
        self.tx.take();
        for handle in self.threads.drain(..) {
            let _ = handle.join();
        }
    }
}

fn worker_loop(rx: &Mutex<Receiver<WriteJob>>, shared: &Shared) {
    loop {
        let job = {
            let guard = rx.lock().unwrap_or_else(|p| p.into_inner());
            match guard.recv() {
                Ok(job) => job,
                Err(_) => return,
            }
        };
        let len = job.data.len() as u64;
        if !shared.stop.load(Ordering::Relaxed)
            && !shared.failed.load(Ordering::Relaxed)
            && !shared.cancel.load(Ordering::Relaxed)
        {
            match write_staged_file(&job.target, &job.data, job.mtime, &shared.made_dirs) {
                Ok(()) => {
                    shared.files.fetch_add(1, Ordering::Relaxed);
                    shared.bytes.fetch_add(len, Ordering::Relaxed);
                }
                Err(err) => {
                    let mut slot = shared.error.lock().unwrap_or_else(|p| p.into_inner());
                    if slot.is_none() {
                        *slot = Some(err);
                    }
                    shared.failed.store(true, Ordering::Relaxed);
                }
            }
        }
        drop(job);
        {
            let mut queued = shared.queued.lock().unwrap_or_else(|p| p.into_inner());
            *queued = queued.saturating_sub(len);
        }
        shared.room.notify_all();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::AtomicUsize;

    fn tmp_dir(tag: &str) -> PathBuf {
        static N: AtomicUsize = AtomicUsize::new(0);
        let dir = std::env::temp_dir().join(format!(
            "mossdl-parwrite-{tag}-{}-{}",
            std::process::id(),
            N.fetch_add(1, Ordering::Relaxed)
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn writes_many_small_files_and_propagates_errors() {
        let dir = tmp_dir("many");
        let cancel = Arc::new(AtomicBool::new(false));
        let pool = ParWriter::new(4, cancel.clone());
        for i in 0..200u32 {
            let path = dir.join(format!("sub{}/file_{i}.txt", i % 5));
            pool.submit(path, format!("payload-{i}").into_bytes(), None)
                .unwrap();
        }
        let (files, bytes) = pool.finish().unwrap();
        assert_eq!(files, 200);
        assert!(bytes > 0);
        assert_eq!(fs::read(dir.join("sub2/file_12.txt")).unwrap(), b"payload-12");

        // Error case: parent path is an existing file
        let err_dir = tmp_dir("err");
        fs::write(err_dir.join("blocker"), b"x").unwrap();
        let pool2 = ParWriter::new(2, cancel);
        pool2
            .submit(err_dir.join("blocker/child.txt"), b"hello".to_vec(), None)
            .unwrap();
        assert!(pool2.finish().is_err());

        let _ = fs::remove_dir_all(&dir);
        let _ = fs::remove_dir_all(&err_dir);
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
}

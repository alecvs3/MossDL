//! `mossdl-archive` — MossDL's first-party pure-Rust parallel archive engine.
//!
//! Supports RAR 5/7, RAR 1.5–4.x, 7z, and ZIP natively across Windows, macOS, and Linux,
//! with:
//! - Block-parallel RAR 5 & LZMA2 solid stream decoding (including x86-64 BMI2 dispatch)
//! - First-class cooperative cancellation across KDF, header scan, and parallel decode pipelines
//! - Zero `.unwrap()` mutex poisoning panics
//! - Unified `long_path`-safe, `SeekBuf`-backed multi-volume & split-archive I/O
//! - Cross-platform RAM budgeting, drive-class detection, real preallocation, APFS/btrfs CoW
//!   deduplication clones, and safe Unix permission restoration
//! - Zero-disk-write streaming ZIP verification with exact damaged byte-span reporting

pub mod archive;
pub(crate) mod codecs;
pub mod entry;
pub mod error;
pub mod parwrite;
pub mod platform;
pub mod volume;

pub use archive::{Archive, DamagedZipEntry, ExtractOptions, Format, Sink, ZipVerifyReport};
pub use entry::{Entry, Redirect, WIN_ATTR_REPARSE_POINT};
pub use error::{Error, Result};
pub use parwrite::{AsyncFileWriter, ParWriter, SMALL_FILE_THRESHOLD};
pub use platform::{
    DriveClass, IoPriority, PREALLOC_THRESHOLD, Priority, apply_origin_mark_open,
    apply_unix_permissions, available_memory, detect_drive_class, finalize_staged_file, long_path,
    memory_budget, open_read, open_staged_file, read_origin_mark, threads, threads_for_path,
    try_cow_clone,
};

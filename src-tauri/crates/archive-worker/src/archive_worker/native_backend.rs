//! First-party pure-Rust archive backend powered by `mossdl-archive` (RAR 1.5–5/7, 7z, ZIP).
//!
//! Enforces MossDL's staging sandbox, `ArchivePolicy` budgets, Win32/macOS/Linux path hardening,
//! cross-thread `PathConflictTracker`, symlink/reparse-point rejection, 7z anti-item skipping,
//! cooperative cancellation, safe Unix permission preservation, APFS/btrfs CoW cloning for
//! RAR 5 deduplication links, and conditional drive-aware `ParWriter` routing with buffer recycling.

use std::borrow::Cow;
use std::collections::{HashMap, HashSet};
use std::fs::{self, File};
use std::io::{self, BufWriter, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::SystemTime;

use mossdl_archive::{
    Archive, AsyncFileWriter, Entry, Error as ArchiveError, ExtractOptions, IoPriority, ParWriter,
    Priority, SMALL_FILE_THRESHOLD, Sink, detect_drive_class, finalize_staged_file, long_path,
    memory_budget, open_staged_file, read_origin_mark, threads, try_cow_clone,
};

use super::formats::ArchiveFormat;
use super::names;
use super::sanitize::{PathConflictTracker, safe_relative};
use super::staging::{
    ArchiveEntrySummary, ArchiveParams, ArchiveSummary, Budget, ExtractResult, PASSWORD_REQUIRED,
    ProgressReporter, PromoteMode, WRONG_PASSWORD, copy_limited, prepare_staging, promote,
    remove_staging,
};

const LARGE_WRITE_BUF: usize = 1 << 20;
const MAX_LINK_CHAIN: usize = 1000;

fn map_error(err: ArchiveError) -> String {
    match err {
        ArchiveError::NeedPassword => PASSWORD_REQUIRED.into(),
        ArchiveError::BadPassword => WRONG_PASSWORD.into(),
        ArchiveError::Canceled => "archive job canceled".into(),
        other => other.to_string(),
    }
}

fn entry_display_name(e: &Entry) -> String {
    if e.raw_name.is_empty() {
        e.name.clone()
    } else {
        names::entry_name(&e.raw_name, Cow::Borrowed(&e.name)).into_owned()
    }
}

fn is_root_dir_entry(e: &Entry, name: &str) -> bool {
    e.is_dir && (name.is_empty() || name == "." || name == "./")
}

/// Files WinRAR stored once and repeats elsewhere (hard links and file copies), paired with
/// the member holding the content. Every other link is refused, as is any link whose target
/// is missing or outside the archive.
fn duplicates<'a>(archive: &'a Archive) -> Result<Vec<(&'a Entry, &'a Entry)>, String> {
    let links: Vec<_> = archive
        .entries()
        .iter()
        .filter(|e| e.redirect.is_some())
        .collect();
    if links.is_empty() {
        return Ok(Vec::new());
    }
    let members: HashMap<&[u8], &Entry> = archive
        .entries()
        .iter()
        .filter(|e| !e.is_dir && !e.is_anti_item)
        .map(|e| (e.raw_name.as_slice(), e))
        .collect();
    let original = |link: &'a Entry| {
        let mut at = link;
        for _ in 0..=links.len().min(MAX_LINK_CHAIN) {
            let Some(to) = &at.redirect else {
                return (!at.is_link).then_some(at);
            };
            if at.is_dir || !to.is_intra_archive_duplicate() {
                return None;
            }
            at = members.get(to.target.as_slice()).copied()?;
        }
        None
    };
    links
        .iter()
        .map(|e| {
            original(e)
                .map(|found| (*e, found))
                .ok_or_else(|| format!("symlink archive entry rejected: {}", entry_display_name(e)))
        })
        .collect()
}

/// Attempts to open `path` with `mossdl-archive`.
/// Returns:
/// - `Ok(Some(archive))` when `mossdl-archive` supports every member.
/// - `Ok(None)` when the archive needs external 7-Zip fallback (RAR 1.3/1.4, custom RarVM, old encryption).
/// - `Err(...)` for missing volumes, password errors, cancellation, I/O errors, or corrupt archives.
pub fn open_native(
    path: &Path,
    password: Option<&str>,
    cancel: Option<&AtomicBool>,
) -> Result<Option<Archive>, String> {
    match Archive::open_cancellable(path, password, cancel) {
        Ok(archive) => match archive.unsupported() {
            Some((entry, ArchiveError::MissingVolume(_))) => Err(format!(
                "a part of this archive is missing; {} is incomplete",
                entry_display_name(entry)
            )),
            Some(_) => Ok(None),
            None => Ok(Some(archive)),
        },
        Err(ArchiveError::OldFormat | ArchiveError::Unsupported(_)) => Ok(None),
        Err(err) => Err(map_error(err)),
    }
}

/// Converts an opened `Archive` into MossDL's `ArchiveEntrySummary` list, rejecting unsafe
/// symlinks/reparse points and skipping 7z anti-items.
pub fn list_entries(archive: &Archive, _format: ArchiveFormat) -> Result<Vec<ArchiveEntrySummary>, String> {
    let raw = archive.entries();
    let sizes: HashMap<&[u8], u64> = duplicates(archive)?
        .into_iter()
        .map(|(copy, original)| (copy.raw_name.as_slice(), original.size))
        .collect();
    let mut entries = Vec::with_capacity(raw.len());
    for e in raw {
        if e.is_anti_item {
            continue;
        }
        let name = entry_display_name(e);
        if is_root_dir_entry(e, &name) {
            continue;
        }
        let copied = e.redirect.as_ref().and_then(|_| sizes.get(e.raw_name.as_slice()));
        if copied.is_none() && e.is_link {
            return Err(format!("symlink archive entry rejected: {name}"));
        }
        entries.push(ArchiveEntrySummary {
            path: name,
            directory: e.is_dir,
            size: if e.is_dir {
                0
            } else {
                copied.copied().unwrap_or(e.size)
            },
            compressed_size: e.packed_size,
            encrypted: e.encrypted && !e.is_dir,
        });
    }
    Ok(entries)
}

struct SharedExtractState {
    staging: PathBuf,
    format: ArchiveFormat,
    max_depth: u32,
    max_files: u64,
    max_bytes: u64,
    files: AtomicU64,
    bytes: AtomicU64,
    cancel: Arc<AtomicBool>,
    made_dirs: Mutex<HashSet<PathBuf>>,
    conflicts: Mutex<PathConflictTracker>,
    first_error: Mutex<Option<String>>,
    par_writer: Option<Arc<ParWriter>>,
    progress: Option<Arc<ProgressReporter>>,
    origin_mark: Option<Arc<[u8]>>,
    mark_disabled: Arc<AtomicBool>,
    async_large_writes: bool,
}

impl SharedExtractState {
    fn record_error(&self, msg: String) -> io::Error {
        let mut slot = self.first_error.lock().unwrap_or_else(|p| p.into_inner());
        if slot.is_none() {
            *slot = Some(msg.clone());
        }
        io::Error::other(msg)
    }

    fn check_cancel(&self) -> io::Result<()> {
        if self.cancel.load(Ordering::Relaxed) {
            return Err(self.record_error("archive job canceled".into()));
        }
        if let Some(pw) = &self.par_writer {
            if let Err(err) = pw.check() {
                return Err(self.record_error(err));
            }
        }
        Ok(())
    }

    fn ensure_dir(&self, dir: &Path) -> io::Result<()> {
        if let Some(pw) = &self.par_writer {
            return pw.ensure_dir(dir).map_err(|e| self.record_error(e));
        }
        let need_create = {
            let guard = self.made_dirs.lock().unwrap_or_else(|p| p.into_inner());
            !guard.contains(dir)
        };
        if need_create {
            let _io = IoPriority::raise();
            fs::create_dir_all(long_path(dir))
                .map_err(|e| self.record_error(format!("create staging dir {}: {e}", dir.display())))?;
            self.made_dirs
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .insert(dir.to_path_buf());
        }
        Ok(())
    }

    fn ensure_parent(&self, target: &Path) -> io::Result<()> {
        if let Some(parent) = target.parent() {
            self.ensure_dir(parent)?;
        }
        Ok(())
    }
}

enum LargeWriter {
    Sync(BufWriter<File>),
    Async(AsyncFileWriter),
}

impl LargeWriter {
    fn write_all(&mut self, bytes: &[u8]) -> io::Result<()> {
        match self {
            Self::Sync(w) => w.write_all(bytes),
            Self::Async(w) => w.write_all(bytes),
        }
    }

    fn finish(self) -> io::Result<File> {
        match self {
            Self::Sync(mut w) => {
                w.flush()?;
                w.into_inner().map_err(|e| e.into_error())
            }
            Self::Async(w) => w.finish(),
        }
    }
}

struct StagedSink {
    sh: Arc<SharedExtractState>,
    cur_path: Option<PathBuf>,
    cur_mtime: Option<SystemTime>,
    cur_mode: Option<u32>,
    cur_size: u64,
    small_buf: Vec<u8>,
    large_writer: Option<LargeWriter>,
    is_large: bool,
}

impl StagedSink {
    fn new(sh: Arc<SharedExtractState>) -> Self {
        Self {
            sh,
            cur_path: None,
            cur_mtime: None,
            cur_mode: None,
            cur_size: 0,
            small_buf: Vec::new(),
            large_writer: None,
            is_large: false,
        }
    }

    fn open_large_writer(&mut self, target: &Path, size_hint: u64) -> io::Result<()> {
        let _io = IoPriority::raise();
        self.sh.ensure_parent(target)?;
        let file = open_staged_file(target, size_hint).map_err(|e| {
            self.sh
                .record_error(format!("create staged file {}: {e}", target.display()))
        })?;
        self.large_writer = Some(if self.sh.async_large_writes {
            LargeWriter::Async(AsyncFileWriter::new(file).map_err(|e| {
                self.sh
                    .record_error(format!("start async writer {}: {e}", target.display()))
            })?)
        } else {
            LargeWriter::Sync(BufWriter::with_capacity(LARGE_WRITE_BUF, file))
        });
        self.is_large = true;
        Ok(())
    }
}

impl Sink for StagedSink {
    fn begin(&mut self, e: &Entry) -> io::Result<bool> {
        self.sh.check_cancel()?;
        if e.is_anti_item {
            return Ok(false);
        }
        let name = entry_display_name(e);
        if is_root_dir_entry(e, &name) {
            return Ok(false);
        }
        if e.is_link {
            return Err(self
                .sh
                .record_error(format!("symlink archive entry rejected: {name}")));
        }
        let safe = safe_relative(&name, self.sh.max_depth).map_err(|err| self.sh.record_error(err))?;
        let conflicted = {
            let mut tracker = self.sh.conflicts.lock().unwrap_or_else(|p| p.into_inner());
            tracker.check_and_record(&safe, e.is_dir)
        };
        if conflicted {
            eprintln!(
                "[ARCHIVE_CONFLICT_SKIPPED] file/dir collision skipped in {}: {name}",
                self.sh.format.as_str()
            );
            return Ok(false);
        }
        let target = self.sh.staging.join(safe);
        if e.is_dir {
            self.sh.ensure_dir(&target)?;
            return Ok(false);
        }
        let next_files = self.sh.files.fetch_add(1, Ordering::Relaxed) + 1;
        if next_files > self.sh.max_files {
            return Err(self
                .sh
                .record_error("archive file-count limit exceeded".into()));
        }
        self.cur_path = Some(target.clone());
        self.cur_mtime = e.mtime;
        self.cur_mode = e.unix_mode;
        self.cur_size = e.size;
        self.large_writer = None;
        if e.size > SMALL_FILE_THRESHOLD {
            self.small_buf.clear();
            self.open_large_writer(&target, e.size)?;
        } else {
            self.is_large = false;
            let want = e.size as usize;
            if let Some(pw) = &self.sh.par_writer {
                self.small_buf = pw.take_buffer(want);
            } else {
                self.small_buf.clear();
                if self.small_buf.capacity() < want {
                    self.small_buf.reserve(want - self.small_buf.capacity());
                }
            }
        }
        Ok(true)
    }

    fn data(&mut self, bytes: &[u8]) -> io::Result<()> {
        self.sh.check_cancel()?;
        if bytes.is_empty() {
            return Ok(());
        }
        let prev = self.sh.bytes.fetch_add(bytes.len() as u64, Ordering::Relaxed);
        let next = prev.saturating_add(bytes.len() as u64);
        if next > self.sh.max_bytes {
            return Err(self
                .sh
                .record_error("archive output-size limit exceeded".into()));
        }
        if let Some(rep) = &self.sh.progress {
            rep.report(next, self.sh.files.load(Ordering::Relaxed), false);
        }
        if self.is_large {
            if let Some(w) = self.large_writer.as_mut() {
                w.write_all(bytes)
                    .map_err(|e| self.sh.record_error(format!("write staged file: {e}")))?;
            }
            return Ok(());
        }
        if (self.small_buf.len() + bytes.len()) as u64 > SMALL_FILE_THRESHOLD {
            let Some(path) = self.cur_path.clone() else {
                return Ok(());
            };
            let hint = self.cur_size.max((self.small_buf.len() + bytes.len()) as u64);
            self.open_large_writer(&path, hint)?;
            if let Some(w) = self.large_writer.as_mut() {
                w.write_all(&self.small_buf)
                    .and_then(|_| w.write_all(bytes))
                    .map_err(|e| self.sh.record_error(format!("write staged file: {e}")))?;
            }
            self.small_buf.clear();
            return Ok(());
        }
        self.small_buf.extend_from_slice(bytes);
        Ok(())
    }

    fn end(&mut self, _: &Entry) -> io::Result<()> {
        let Some(path) = self.cur_path.take() else {
            return Ok(());
        };
        if self.is_large {
            let _io = IoPriority::raise();
            if let Some(w) = self.large_writer.take() {
                let file = w.finish().map_err(|e| {
                    self.sh
                        .record_error(format!("finish staged file {}: {e}", path.display()))
                })?;
                finalize_staged_file(
                    &path,
                    &file,
                    self.cur_mtime,
                    self.cur_mode,
                    self.sh.origin_mark.as_deref(),
                    &self.sh.mark_disabled,
                );
                drop(file);
            }
            return Ok(());
        }
        if let Some(pw) = &self.sh.par_writer {
            let data = std::mem::take(&mut self.small_buf);
            pw.submit_with_mode(path, data, self.cur_mtime, self.cur_mode)
                .map_err(|e| self.sh.record_error(e))?;
            return Ok(());
        }
        let _io = IoPriority::raise();
        self.sh.ensure_parent(&path)?;
        let mut file = open_staged_file(&path, self.small_buf.len() as u64).map_err(|e| {
            self.sh
                .record_error(format!("create staged file {}: {e}", path.display()))
        })?;
        file.write_all(&self.small_buf).map_err(|e| {
            self.sh
                .record_error(format!("write staged file {}: {e}", path.display()))
        })?;
        finalize_staged_file(
            &path,
            &file,
            self.cur_mtime,
            self.cur_mode,
            self.sh.origin_mark.as_deref(),
            &self.sh.mark_disabled,
        );
        drop(file);
        Ok(())
    }
}

/// Restores WinRAR deduplicated files (kinds 4 & 5) using OS CoW clones (`clonefile` / `FICLONE`)
/// when available and budget-checked buffered copies otherwise.
fn write_duplicates(
    archive: &Archive,
    staging: &Path,
    max_depth: u32,
    budget: &mut Budget,
    origin_mark: Option<&[u8]>,
    mark_disabled: &AtomicBool,
    progress: Option<&ProgressReporter>,
) -> Result<(), String> {
    for (copy, original) in duplicates(archive)? {
        let name = entry_display_name(copy);
        let source = staging.join(safe_relative(&entry_display_name(original), max_depth)?);
        let target = staging.join(safe_relative(&name, max_depth)?);
        let failed = |e: io::Error| format!("copy repeated file {name}: {e}");
        budget.add_file().map_err(|e| e.to_string())?;
        if let Some(parent) = target.parent() {
            fs::create_dir_all(long_path(parent)).map_err(failed)?;
        }
        // Account for expanded bytes before fast-cloning so output budgets stay exact.
        let cloned = if budget.bytes.saturating_add(original.size) <= budget.max_bytes
            && try_cow_clone(&source, &target).unwrap_or(false)
        {
            budget.add_bytes(original.size).map_err(|e| e.to_string())?;
            if let Ok(file) = fs::OpenOptions::new().write(true).open(long_path(&target)) {
                finalize_staged_file(
                    &target,
                    &file,
                    copy.mtime,
                    copy.unix_mode.or(original.unix_mode),
                    origin_mark,
                    mark_disabled,
                );
            }
            true
        } else {
            false
        };
        if !cloned {
            let mut input = File::open(long_path(&source)).map_err(failed)?;
            let mut file = open_staged_file(&target, original.size).map_err(failed)?;
            let copied = copy_limited(&mut input, &mut file, budget).map_err(|e| e.to_string())?;
            if copied != original.size {
                return Err(format!("copy repeated file {name}: the original is incomplete"));
            }
            finalize_staged_file(
                &target,
                &file,
                copy.mtime,
                copy.unix_mode.or(original.unix_mode),
                origin_mark,
                mark_disabled,
            );
        }
        if let Some(rep) = progress {
            rep.report(budget.bytes, budget.files, false);
        }
    }
    Ok(())
}

/// Extracts `archive` into staging via `mossdl-archive` + drive-aware conditional `ParWriter`,
/// then atomically promotes into `output`.
pub fn extract(
    archive: &mut Archive,
    format: ArchiveFormat,
    params: &ArchiveParams,
    summary: &ArchiveSummary,
    cancel: Arc<AtomicBool>,
    output: &Path,
    progress: Option<Arc<ProgressReporter>>,
) -> Result<ExtractResult, String> {
    if archive.needs_password() {
        if params.resolved_password().is_none() {
            return Err(PASSWORD_REQUIRED.into());
        }
        archive
            .verify_password_cancellable(Some(&cancel))
            .map_err(map_error)?;
    }

    if let Some(rep) = &progress {
        rep.report(0, 0, true);
    }

    let staging = prepare_staging(output, params.job_id.as_deref().unwrap_or("job"))?;
    let result = (|| {
        let archive_path = Path::new(&params.path);
        let origin_mark = read_origin_mark(archive_path);
        let mark_disabled = Arc::new(AtomicBool::new(false));
        let drive = detect_drive_class(&staging);
        let cores = threads();
        let writer_threads = drive.writer_threads(cores);
        let use_parwriter = archive.is_solid() || drive.is_seek_sensitive();
        let par_writer = use_parwriter.then(|| {
            Arc::new(ParWriter::with_origin_mark(
                writer_threads,
                cancel.clone(),
                origin_mark.clone(),
                mark_disabled.clone(),
            ))
        });

        let shared = Arc::new(SharedExtractState {
            staging: staging.clone(),
            format,
            max_depth: params.policy.max_nesting_depth,
            max_files: params.policy.max_file_count,
            max_bytes: summary.expanded_bytes.min(params.policy.max_output_bytes),
            files: AtomicU64::new(0),
            bytes: AtomicU64::new(0),
            cancel: cancel.clone(),
            made_dirs: Mutex::new(HashSet::new()),
            conflicts: Mutex::new(PathConflictTracker::default()),
            first_error: Mutex::new(None),
            par_writer: par_writer.clone(),
            progress: progress.clone(),
            origin_mark: origin_mark.clone(),
            mark_disabled: mark_disabled.clone(),
            async_large_writes: use_parwriter,
        });

        let worker_threads = if use_parwriter {
            cores
        } else {
            cores.min(writer_threads)
        };

        let opts = ExtractOptions {
            threads: worker_threads,
            priority: Priority::Normal,
            memory_budget: memory_budget(),
            cancel: Some(cancel.clone()),
        };

        let extract_res =
            archive.extract_parallel_with_options(&opts, || StagedSink::new(shared.clone()));
        if let Err(err) = extract_res {
            if let Some(pw) = &par_writer {
                pw.abandon();
            }
            let recorded = shared
                .first_error
                .lock()
                .unwrap_or_else(|p| p.into_inner())
                .take();
            drop(shared);
            drop(par_writer);
            return Err(recorded.unwrap_or_else(|| map_error(err)));
        }

        let files = shared.files.load(Ordering::Relaxed);
        let bytes = shared.bytes.load(Ordering::Relaxed);
        let recorded_err = shared
            .first_error
            .lock()
            .unwrap_or_else(|p| p.into_inner())
            .take();
        drop(shared);
        if let Some(pw) = par_writer {
            match Arc::try_unwrap(pw) {
                Ok(pw) => {
                    pw.finish()?;
                }
                Err(arc) => {
                    arc.check()?;
                }
            }
        }
        if let Some(err) = recorded_err {
            return Err(err);
        }
        let mut budget = Budget {
            bytes,
            files,
            max_bytes: summary.expanded_bytes.min(params.policy.max_output_bytes),
            max_files: params.policy.max_file_count,
            cancel,
        };
        write_duplicates(
            archive,
            &staging,
            params.policy.max_nesting_depth,
            &mut budget,
            origin_mark.as_deref(),
            &mark_disabled,
            progress.as_deref(),
        )?;
        if let Some(rep) = &progress {
            rep.report_phase("finalizing", budget.bytes, budget.files);
        }
        let outcome = promote(
            archive_path,
            &staging,
            output,
            PromoteMode::Native {
                file_count: budget.files,
            },
        )?;
        Ok(ExtractResult::completed(output, &budget, outcome))
    })();

    if result.is_err() {
        remove_staging(&staging);
    }
    result
}

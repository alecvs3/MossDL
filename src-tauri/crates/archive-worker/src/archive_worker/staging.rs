//! Staging directory lifecycle, budget/policy enforcement, and atomic promote.

use serde::{Deserialize, Serialize};
use std::collections::HashSet;
use std::fs::{self, File};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use std::sync::{
    Arc, Mutex,
    atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering},
};
use std::time::Instant;

use mossdl_archive::threads_for_path;
use super::sanitize::{entry_key, long_path, rename_with_retry, safe_relative};

/// Minimum interval between emitted JSON-RPC `progress` notifications (milliseconds).
const PROGRESS_EMIT_INTERVAL_MS: u64 = 150;

/// Thread-safe, lock-free-throttled JSON-RPC 2.0 progress emitter.
/// Emits `{"jsonrpc":"2.0","method":"progress","params":{...}}` lines to worker stdout
/// so the supervisor gets real-time extracted bytes, total uncompressed bytes, file counts,
/// and EMA-smoothed extraction speed without polling `os.walk(staging)`.
pub struct ProgressReporter {
    output: Arc<Mutex<io::Stdout>>,
    job_id: String,
    total_bytes: u64,
    total_files: u64,
    started_at: Instant,
    last_emit_ms: AtomicU64,
    rate_state: Mutex<(Instant, u64, f64)>,
}

impl ProgressReporter {
    pub fn new(
        output: Arc<Mutex<io::Stdout>>,
        job_id: String,
        total_bytes: u64,
        total_files: u64,
    ) -> Arc<Self> {
        let now = Instant::now();
        Arc::new(Self {
            output,
            job_id,
            total_bytes,
            total_files,
            started_at: now,
            last_emit_ms: AtomicU64::new(0),
            rate_state: Mutex::new((now, 0, 0.0)),
        })
    }

    /// Emits a progress notification if at least `PROGRESS_EMIT_INTERVAL_MS` has elapsed
    /// (or immediately when `force` is true). Safe to call from hot parallel worker threads.
    pub fn report(&self, extracted_bytes: u64, extracted_files: u64, force: bool) {
        let elapsed_ms = self.started_at.elapsed().as_millis() as u64;
        if !force {
            let prev = self.last_emit_ms.load(Ordering::Relaxed);
            if elapsed_ms.saturating_sub(prev) < PROGRESS_EMIT_INTERVAL_MS {
                return;
            }
            if self
                .last_emit_ms
                .compare_exchange(prev, elapsed_ms, Ordering::Relaxed, Ordering::Relaxed)
                .is_err()
            {
                return;
            }
        } else {
            self.last_emit_ms.store(elapsed_ms, Ordering::Relaxed);
        }

        let speed_bps = {
            let mut st = self.rate_state.lock().unwrap_or_else(|p| p.into_inner());
            let now = Instant::now();
            let dt = now.duration_since(st.0).as_secs_f64();
            if dt >= 0.05 && extracted_bytes >= st.1 {
                let inst = (extracted_bytes - st.1) as f64 / dt;
                st.2 = if st.2 > 0.0 {
                    st.2 * 0.45 + inst * 0.55
                } else {
                    inst
                };
                st.0 = now;
                st.1 = extracted_bytes;
            } else if st.2 == 0.0 && extracted_bytes > 0 {
                let total_dt = now.duration_since(self.started_at).as_secs_f64();
                if total_dt >= 0.02 {
                    st.2 = extracted_bytes as f64 / total_dt;
                }
            }
            st.2
        };

        let notif = serde_json::json!({
            "jsonrpc": "2.0",
            "method": "progress",
            "params": {
                "job_id": self.job_id,
                "phase": "extracting",
                "extracted_bytes": extracted_bytes,
                "total_bytes": self.total_bytes,
                "extracted_files": extracted_files,
                "total_files": self.total_files,
                "speed_bps": speed_bps.round(),
            }
        });
        if let Ok(mut w) = self.output.lock() {
            let _ = writeln!(w, "{notif}");
            let _ = w.flush();
        }
    }

    /// Emit an explicit lifecycle phase notification (e.g. `"finalizing"` before
    /// directory promotion) so the UI never looks frozen at 100% during AV scans.
    pub fn report_phase(&self, phase: &str, extracted_bytes: u64, extracted_files: u64) {
        let notif = serde_json::json!({
            "jsonrpc": "2.0",
            "method": "progress",
            "params": {
                "job_id": self.job_id,
                "phase": phase,
                "extracted_bytes": extracted_bytes,
                "total_bytes": self.total_bytes,
                "extracted_files": extracted_files,
                "total_files": self.total_files,
                "speed_bps": 0.0,
            }
        });
        if let Ok(mut w) = self.output.lock() {
            let _ = writeln!(w, "{notif}");
            let _ = w.flush();
        }
    }
}

pub const STAGING_PREFIX: &str = ".transfer-archive-staging-";
pub const COMPLETE_PREFIX: &str = ".transfer-archive-complete-";

/// Prefix for disk-space errors mapped to RPC code `ARCHIVE_NO_SPACE`.
pub const NO_SPACE: &str = "not enough free space to extract";
/// Prefix for missing-password errors mapped to RPC code `ARCHIVE_PASSWORD_REQUIRED`.
pub const PASSWORD_REQUIRED: &str = "password_required: archive password is required";
/// Prefix for wrong-password errors mapped to RPC code `ARCHIVE_WRONG_PASSWORD`.
pub const WRONG_PASSWORD: &str = "wrong_password: archive password is incorrect";

#[derive(Debug, Clone, Deserialize)]
pub struct ArchivePolicy {
    #[serde(default = "default_max_output")]
    pub max_output_bytes: u64,
    #[serde(default = "default_max_files")]
    pub max_file_count: u64,
    #[serde(default = "default_max_depth")]
    pub max_nesting_depth: u32,
    #[serde(default = "default_max_ratio")]
    pub max_compression_ratio: u64,
    #[serde(default = "default_min_free")]
    pub minimum_free_space: u64,
}

fn default_max_output() -> u64 {
    500 * 1024 * 1024 * 1024
}
fn default_max_files() -> u64 {
    100_000
}
fn default_max_depth() -> u32 {
    32
}
fn default_max_ratio() -> u64 {
    1_000
}
fn default_min_free() -> u64 {
    1024 * 1024 * 1024
}

impl Default for ArchivePolicy {
    fn default() -> Self {
        Self {
            max_output_bytes: default_max_output(),
            max_file_count: default_max_files(),
            max_nesting_depth: default_max_depth(),
            max_compression_ratio: default_max_ratio(),
            minimum_free_space: default_min_free(),
        }
    }
}

#[derive(Debug, Deserialize, Clone)]
pub struct ArchiveParams {
    pub path: String,
    #[serde(default)]
    pub output_directory: Option<String>,
    #[serde(default)]
    #[allow(dead_code)]
    pub password_ref: Option<String>,
    /// Optional password supplied by supervisor over JSON-RPC stdin (never logged or passed on argv).
    #[serde(default)]
    pub password: Option<String>,
    #[serde(default)]
    pub job_id: Option<String>,
    /// When true, refuse external CLI fallbacks (e.g. 7z.exe argv) for safe password probing.
    #[serde(default)]
    pub no_external: bool,
    #[serde(default)]
    pub policy: ArchivePolicy,
}

impl ArchiveParams {
    pub fn resolved_password(&self) -> Option<&str> {
        self.password.as_deref().filter(|p| !p.is_empty())
    }
}

#[derive(Debug, Serialize, Clone)]
pub struct ArchiveEntrySummary {
    pub path: String,
    pub directory: bool,
    pub size: u64,
    pub compressed_size: u64,
    pub encrypted: bool,
}

#[derive(Debug, Serialize)]
pub struct ArchiveSummary {
    pub format: String,
    pub entries: Vec<ArchiveEntrySummary>,
    pub expanded_bytes: u64,
    pub encrypted: bool,
}

#[derive(Debug, Serialize, Default)]
pub struct ExtractResult {
    pub output_directory: String,
    pub files: u64,
    pub bytes: u64,
    pub status: String,
    pub sentinel_path: Option<String>,
    pub promoted_files: u64,
    pub skipped_existing_files: u64,
    pub staging_removed: bool,
}

#[derive(Debug, Default, Clone, Copy)]
pub struct PromoteOutcome {
    pub promoted_files: u64,
    pub skipped_existing_files: u64,
}

impl ExtractResult {
    pub fn completed(output: &Path, budget: &Budget, outcome: PromoteOutcome) -> Self {
        Self {
            output_directory: output.display().to_string(),
            files: budget.files,
            bytes: budget.bytes,
            status: "completed".into(),
            sentinel_path: None,
            promoted_files: outcome.promoted_files,
            skipped_existing_files: outcome.skipped_existing_files,
            staging_removed: true,
        }
    }
}

pub struct Budget {
    pub bytes: u64,
    pub files: u64,
    pub max_bytes: u64,
    pub max_files: u64,
    pub cancel: Arc<AtomicBool>,
}

impl Budget {
    pub fn check(&self) -> io::Result<()> {
        if self.cancel.load(Ordering::Relaxed) {
            return Err(io::Error::new(
                io::ErrorKind::Interrupted,
                "archive job canceled",
            ));
        }
        Ok(())
    }

    pub fn add_file(&mut self) -> io::Result<()> {
        self.check()?;
        self.files = self
            .files
            .checked_add(1)
            .ok_or_else(|| io::Error::other("file count overflow"))?;
        if self.files > self.max_files {
            return Err(io::Error::other("archive file-count limit exceeded"));
        }
        Ok(())
    }

    pub fn add_bytes(&mut self, count: u64) -> io::Result<()> {
        self.check()?;
        let next = self
            .bytes
            .checked_add(count)
            .ok_or_else(|| io::Error::other("output size overflow"))?;
        if next > self.max_bytes {
            return Err(io::Error::other("archive output-size limit exceeded"));
        }
        self.bytes = next;
        Ok(())
    }
}

pub fn format_bytes(bytes: u64) -> String {
    const GIB: f64 = 1024.0 * 1024.0 * 1024.0;
    const MIB: f64 = 1024.0 * 1024.0;
    let value = bytes as f64;
    if value >= GIB {
        format!("{:.1} GB", value / GIB)
    } else {
        format!("{:.0} MB", (value / MIB).ceil())
    }
}

pub fn fs2_free(path: &Path) -> io::Result<u64> {
    fs2::available_space(path).map_err(|e| io::Error::other(e.to_string()))
}

pub fn space_root(params: &ArchiveParams, archive: &Path) -> PathBuf {
    let start = params
        .output_directory
        .as_deref()
        .map(PathBuf::from)
        .and_then(|output| output.parent().map(Path::to_path_buf))
        .or_else(|| archive.parent().map(Path::to_path_buf))
        .unwrap_or_else(|| PathBuf::from("."));
    let mut current = start.as_path();
    loop {
        if current.exists() {
            return current.to_path_buf();
        }
        match current.parent() {
            Some(parent) => current = parent,
            None => return start,
        }
    }
}

/// Output must fit the configured limit and leave headroom on the drive:
/// at most 80% of free space, and never below `minimum_free_space`.
pub fn check_output_budget(
    expanded: u64,
    free: Option<u64>,
    policy: &ArchivePolicy,
    root: &Path,
) -> Result<(), String> {
    if expanded > policy.max_output_bytes {
        return Err(format!(
            "archive would extract to {}, over the {} output limit",
            format_bytes(expanded),
            format_bytes(policy.max_output_bytes)
        ));
    }
    let Some(free) = free else {
        return Ok(());
    };
    let needed = expanded
        .saturating_add(expanded / 4)
        .max(expanded.saturating_add(policy.minimum_free_space));
    if free < needed {
        return Err(format!(
            "{NO_SPACE}: the archive unpacks to {}, which needs {} free on {} ({} available)",
            format_bytes(expanded),
            format_bytes(needed),
            root.display(),
            format_bytes(free)
        ));
    }
    Ok(())
}

pub fn validate_entries(
    entries: &[ArchiveEntrySummary],
    policy: &ArchivePolicy,
    root: &Path,
) -> Result<u64, String> {
    if entries.len() as u64 > policy.max_file_count {
        return Err("archive file-count limit exceeded".into());
    }
    let mut paths = HashSet::new();
    let mut expanded = 0u64;
    for entry in entries {
        let safe = safe_relative(&entry.path, policy.max_nesting_depth)?;
        if !paths.insert(entry_key(&safe)) {
            return Err(format!("duplicate archive path: {}", entry.path));
        }
        if entry.size > 0
            && entry.compressed_size > 0
            && entry.size / entry.compressed_size.max(1) > policy.max_compression_ratio
        {
            return Err(format!("compression-ratio limit exceeded: {}", entry.path));
        }
        expanded = expanded
            .checked_add(entry.size)
            .ok_or_else(|| "expanded size overflow".to_string())?;
    }
    check_output_budget(expanded, fs2_free(root).ok(), policy, root)?;
    Ok(expanded)
}

pub fn copy_limited<R: Read + ?Sized, W: Write>(
    reader: &mut R,
    writer: &mut W,
    budget: &mut Budget,
) -> io::Result<u64> {
    let mut buffer = vec![0u8; 256 * 1024];
    let mut copied = 0u64;
    loop {
        budget.check()?;
        let count = reader.read(&mut buffer)?;
        if count == 0 {
            break;
        }
        budget.add_bytes(count as u64)?;
        writer.write_all(&buffer[..count])?;
        copied += count as u64;
    }
    Ok(copied)
}

pub fn safe_job_id(job_id: &str) -> String {
    job_id
        .chars()
        .map(|c| if c.is_ascii_alphanumeric() { c } else { '_' })
        .collect()
}

pub fn staging_directory(output: &Path, job_id: &str) -> Result<PathBuf, String> {
    let parent = output.parent().ok_or("archive output has no parent")?;
    fs::create_dir_all(long_path(parent)).map_err(|e| e.to_string())?;
    Ok(parent.join(format!("{STAGING_PREFIX}{}", safe_job_id(job_id))))
}

pub fn prepare_staging(output: &Path, job_id: &str) -> Result<PathBuf, String> {
    let staging = staging_directory(output, job_id)?;
    let lp = long_path(&staging);
    if lp.exists() {
        fs::remove_dir_all(&lp).map_err(|e| format!("remove staging: {e}"))?;
    }
    fs::create_dir_all(&lp).map_err(|e| format!("create staging: {e}"))?;
    Ok(staging)
}

pub fn completion_sentinel_path(output: &Path, job_id: &str) -> PathBuf {
    output.join(format!("{COMPLETE_PREFIX}{}", safe_job_id(job_id)))
}

pub fn write_completion_sentinel(output: &Path, job_id: &str) -> Result<PathBuf, String> {
    let sentinel = completion_sentinel_path(output, job_id);
    let payload = serde_json::json!({"job_id": job_id, "state": "completed"}).to_string();
    let mut file =
        File::create(long_path(&sentinel)).map_err(|e| format!("write completion sentinel: {e}"))?;
    file.write_all(payload.as_bytes())
        .and_then(|_| file.write_all(b"\n"))
        .and_then(|_| file.sync_all())
        .map_err(|e| format!("write completion sentinel: {e}"))?;
    Ok(sentinel)
}

pub fn remove_staging(staging: &Path) {
    let lp = long_path(staging);
    if !lp.exists() {
        return;
    }
    if let Err(error) = fs::remove_dir_all(&lp) {
        eprintln!(
            "archive-worker: staging cleanup failed for {}: {error}",
            staging.display()
        );
    }
}

fn files_equal(first: &Path, second: &Path) -> Result<bool, String> {
    let first_lp = long_path(first);
    let second_lp = long_path(second);
    let first_size = fs::metadata(&first_lp).map_err(|e| e.to_string())?.len();
    let second_size = fs::metadata(&second_lp).map_err(|e| e.to_string())?.len();
    if first_size != second_size {
        return Ok(false);
    }
    let mut left = File::open(&first_lp).map_err(|e| e.to_string())?;
    let mut right = File::open(&second_lp).map_err(|e| e.to_string())?;
    let mut left_buffer = vec![0u8; 64 * 1024];
    let mut right_buffer = vec![0u8; 64 * 1024];
    loop {
        let left_count = left.read(&mut left_buffer).map_err(|e| e.to_string())?;
        let right_count = right.read(&mut right_buffer).map_err(|e| e.to_string())?;
        if left_count != right_count || left_buffer[..left_count] != right_buffer[..right_count] {
            return Ok(false);
        }
        if left_count == 0 {
            return Ok(true);
        }
    }
}

/// How staging contents were produced — determines whether post-staging audit/MOTW pass is needed.
#[derive(Clone, Copy, Debug)]
pub enum PromoteMode {
    /// Written directly by `mossdl-archive` / `tar` / single-compressed extractors: symlinks
    /// were already rejected and download-origin marks were stamped inline during write.
    Native { file_count: u64 },
    /// Written by external `7z.exe`: requires full post-staging symlink audit and MOTW carry-over.
    External,
}

struct MoveOp {
    src: PathBuf,
    dst: PathBuf,
}

/// Recursively audits external-tool staging for symlinks/special files and counts regular files.
fn audit_external_staging(staging: &Path) -> Result<u64, String> {
    let mut files = 0u64;
    let mut pending = vec![staging.to_path_buf()];
    while let Some(directory) = pending.pop() {
        for entry in fs::read_dir(long_path(&directory)).map_err(|e| e.to_string())? {
            let entry = entry.map_err(|e| e.to_string())?;
            let path = directory.join(entry.file_name());
            let meta = fs::symlink_metadata(long_path(&path)).map_err(|e| e.to_string())?;
            if meta.file_type().is_symlink() {
                return Err(format!(
                    "symlink staged archive entry rejected: {}",
                    path.display()
                ));
            } else if meta.is_dir() {
                pending.push(path);
            } else if meta.is_file() {
                files += 1;
            } else {
                return Err(format!(
                    "unsupported staged archive entry: {}",
                    path.display()
                ));
            }
        }
    }
    Ok(files)
}

/// Plans an atomic subtree merge from `src_dir` into an existing `dst_dir`.
///
/// Any child whose target path does not yet exist in `dst_dir` is scheduled as a single whole-
/// subtree `rename` without descending into it — turning 1,000-file extractions into O(top-level)
/// metadata operations while still validating every existing collision before any mutation occurs.
fn plan_merge(
    src_dir: &Path,
    dst_dir: &Path,
    moves: &mut Vec<MoveOp>,
    skipped_existing: &mut u64,
) -> Result<(), String> {
    for entry in fs::read_dir(long_path(src_dir)).map_err(|e| e.to_string())? {
        let entry = entry.map_err(|e| e.to_string())?;
        let name = entry.file_name();
        let src_child = src_dir.join(&name);
        let dst_child = dst_dir.join(&name);
        let src_ft = entry.file_type().map_err(|e| e.to_string())?;
        if src_ft.is_symlink() {
            return Err(format!(
                "symlink staged archive entry rejected: {}",
                src_child.display()
            ));
        }
        let dst_lp = long_path(&dst_child);
        if !dst_lp.exists() {
            moves.push(MoveOp {
                src: src_child,
                dst: dst_child,
            });
            continue;
        }
        let dst_is_dir = dst_lp.is_dir();
        if src_ft.is_dir() {
            if !dst_is_dir {
                return Err(format!(
                    "archive output path conflicts with directory: {}",
                    dst_child.display()
                ));
            }
            plan_merge(&src_child, &dst_child, moves, skipped_existing)?;
        } else if src_ft.is_file() {
            if dst_is_dir {
                return Err(format!(
                    "archive output path conflicts with directory: {}",
                    dst_child.display()
                ));
            }
            if files_equal(&src_child, &dst_child)? {
                *skipped_existing += 1;
                continue;
            }
            return Err(format!(
                "archive output file differs from staged payload: {}",
                dst_child.display()
            ));
        } else {
            return Err(format!(
                "unsupported staged archive entry: {}",
                src_child.display()
            ));
        }
    }
    Ok(())
}

/// Move staged contents into `output` atomically (whole-dir rename when `output` is absent,
/// subtree-atomic merge when `output` already exists).
pub fn promote(
    archive: &Path,
    staging: &Path,
    output: &Path,
    mode: PromoteMode,
) -> Result<PromoteOutcome, String> {
    let total_files = match mode {
        PromoteMode::Native { file_count } => file_count,
        PromoteMode::External => {
            super::origin_mark::carry_over(archive, staging)?;
            audit_external_staging(staging)?
        }
    };

    let output_lp = long_path(output);
    if !output_lp.exists() {
        rename_with_retry(staging, output).map_err(|e| e.to_string())?;
        return Ok(PromoteOutcome {
            promoted_files: total_files,
            skipped_existing_files: 0,
        });
    }
    if !output_lp.is_dir() {
        return Err("archive output path is not a directory".into());
    }

    // Validate every collision and plan minimal subtree renames BEFORE mutating `output`.
    let mut moves = Vec::new();
    let mut skipped_existing = 0u64;
    plan_merge(staging, output, &mut moves, &mut skipped_existing)?;

    if moves.len() >= 64 {
        let threads = threads_for_path(output).min(moves.len());
        let next = AtomicUsize::new(0);
        let first_err: Mutex<Option<String>> = Mutex::new(None);
        std::thread::scope(|scope| {
            for _ in 0..threads {
                scope.spawn(|| loop {
                    if first_err
                        .lock()
                        .unwrap_or_else(|p| p.into_inner())
                        .is_some()
                    {
                        return;
                    }
                    let idx = next.fetch_add(1, Ordering::Relaxed);
                    let Some(op) = moves.get(idx) else {
                        return;
                    };
                    if let Err(e) = rename_with_retry(&op.src, &op.dst) {
                        let mut slot = first_err.lock().unwrap_or_else(|p| p.into_inner());
                        if slot.is_none() {
                            *slot = Some(e.to_string());
                        }
                        return;
                    }
                });
            }
        });
        if let Some(err) = first_err.into_inner().unwrap_or_else(|p| p.into_inner()) {
            return Err(err);
        }
    } else {
        for op in &moves {
            rename_with_retry(&op.src, &op.dst).map_err(|e| e.to_string())?;
        }
    }

    fs::remove_dir_all(long_path(staging)).map_err(|e| format!("remove staging: {e}"))?;
    Ok(PromoteOutcome {
        promoted_files: total_files.saturating_sub(skipped_existing),
        skipped_existing_files: skipped_existing,
    })
}

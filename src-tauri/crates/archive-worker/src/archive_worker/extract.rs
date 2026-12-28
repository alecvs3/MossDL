//! Archive extractors: single-pass TAR/compressed-TAR, single compressed files, and
//! external 7-Zip fallback for legacy formats (RAR 1.3/1.4, custom RarVM, RAR 1.5/2.0 encryption).
//!
//! Primary RAR 1.5–5/7, 7z, and ZIP extraction runs through `native_backend` (`mossdl-archive`).

use mossdl_archive::volume::source_len;
use mossdl_archive::{
    IoPriority, ParWriter, SMALL_FILE_THRESHOLD, finalize_staged_file, long_path, open_staged_file,
    read_origin_mark, threads_for_path,
};
use std::collections::HashSet;
use std::fs;
use std::io::{Read, Write};
use std::path::Path;
use std::sync::{Arc, atomic::AtomicBool};
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use tar::Archive as TarArchive;

use super::formats::{ArchiveFormat, open_stream, single_output_name};
use super::rar_external;
use super::sanitize::{PathConflictTracker, entry_key, safe_relative};
use super::staging::{
    ArchiveParams, ArchiveSummary, Budget, ExtractResult, PASSWORD_REQUIRED, ProgressReporter,
    PromoteMode, check_output_budget, copy_limited, fs2_free, prepare_staging, promote,
    remove_staging, space_root,
};

fn read_small_or_stream<R: Read + ?Sized>(
    reader: &mut R,
    target: &Path,
    size_hint: u64,
    budget: &mut Budget,
    pool: &ParWriter,
    mtime: Option<SystemTime>,
    unix_mode: Option<u32>,
    origin_mark: Option<&[u8]>,
    mark_disabled: &AtomicBool,
    progress: Option<&ProgressReporter>,
) -> Result<(), String> {
    if size_hint <= SMALL_FILE_THRESHOLD {
        let cap = (size_hint as usize).min(SMALL_FILE_THRESHOLD as usize);
        let mut data = pool.take_buffer(cap);
        let mut buf = [0u8; 64 * 1024];
        let mut spilled = false;
        loop {
            budget.check().map_err(|e| e.to_string())?;
            let n = reader.read(&mut buf).map_err(|e| e.to_string())?;
            if n == 0 {
                break;
            }
            budget.add_bytes(n as u64).map_err(|e| e.to_string())?;
            if let Some(rep) = progress {
                rep.report(budget.bytes, budget.files, false);
            }
            data.extend_from_slice(&buf[..n]);
            if data.len() as u64 > SMALL_FILE_THRESHOLD {
                spilled = true;
                break;
            }
        }
        if !spilled {
            pool.submit_with_mode(target.to_path_buf(), data, mtime, unix_mode)?;
            return Ok(());
        }
        let _io = IoPriority::raise();
        if let Some(parent) = target.parent() {
            fs::create_dir_all(long_path(parent)).map_err(|e| e.to_string())?;
        }
        let mut file = open_staged_file(target, size_hint).map_err(|e| e.to_string())?;
        file.write_all(&data).map_err(|e| e.to_string())?;
        drop(data);
        copy_limited_stream(reader, &mut file, budget, progress)?;
        finalize_staged_file(target, &file, mtime, unix_mode, origin_mark, mark_disabled);
        return Ok(());
    }

    let _io = IoPriority::raise();
    if let Some(parent) = target.parent() {
        fs::create_dir_all(long_path(parent)).map_err(|e| e.to_string())?;
    }
    let mut file = open_staged_file(target, size_hint).map_err(|e| e.to_string())?;
    copy_limited_stream(reader, &mut file, budget, progress)?;
    finalize_staged_file(target, &file, mtime, unix_mode, origin_mark, mark_disabled);
    Ok(())
}

fn copy_limited_stream<R: Read + ?Sized, W: Write>(
    reader: &mut R,
    writer: &mut W,
    budget: &mut Budget,
    progress: Option<&ProgressReporter>,
) -> Result<(), String> {
    let mut buffer = vec![0u8; 1024 * 1024];
    loop {
        budget.check().map_err(|e| e.to_string())?;
        let count = reader.read(&mut buffer).map_err(|e| e.to_string())?;
        if count == 0 {
            break;
        }
        budget.add_bytes(count as u64).map_err(|e| e.to_string())?;
        if let Some(rep) = progress {
            rep.report(budget.bytes, budget.files, false);
        }
        writer
            .write_all(&buffer[..count])
            .map_err(|e| e.to_string())?;
    }
    Ok(())
}

/// Single-pass TAR / compressed-TAR extraction (no pre-scan double decompression).
pub fn extract_tar(
    params: &ArchiveParams,
    format: ArchiveFormat,
    cancel: Arc<AtomicBool>,
    output: &Path,
    progress: Option<Arc<ProgressReporter>>,
) -> Result<ExtractResult, String> {
    let path = Path::new(&params.path);
    let root = space_root(params, path);
    check_output_budget(0, fs2_free(&root).ok(), &params.policy, &root)?;
    let source_bytes = source_len(path).unwrap_or(0).max(1);
    let ratio_byte_cap = if params.policy.max_compression_ratio > 0 {
        source_bytes.saturating_mul(params.policy.max_compression_ratio)
    } else {
        u64::MAX
    };

    let staging = prepare_staging(output, params.job_id.as_deref().unwrap_or("job"))?;
    let result = (|| {
        let reader = open_stream(format, path)?;
        let mut archive = TarArchive::new(reader);
        let mut budget = Budget {
            bytes: 0,
            files: 0,
            max_bytes: params.policy.max_output_bytes,
            max_files: params.policy.max_file_count,
            cancel: cancel.clone(),
        };
        let mut seen_paths = HashSet::new();
        let mut conflicts = PathConflictTracker::default();
        let mut last_space_check = 0u64;
        let origin_mark = read_origin_mark(path);
        let mark_disabled = Arc::new(AtomicBool::new(false));
        let pool = ParWriter::with_origin_mark(
            threads_for_path(&staging),
            cancel,
            origin_mark.clone(),
            mark_disabled.clone(),
        );

        let loop_res = (|| -> Result<(), String> {
            for item in archive.entries().map_err(|e| e.to_string())? {
                let mut entry = item.map_err(|e| e.to_string())?;
                budget.check().map_err(|e| e.to_string())?;
                pool.check()?;
                let kind = entry.header().entry_type();
                if kind.is_symlink() || kind.is_hard_link() || (!kind.is_file() && !kind.is_dir()) {
                    return Err(format!("unsafe TAR entry rejected: {:?}", kind));
                }
                let raw_name = entry
                    .path()
                    .map_err(|e| e.to_string())?
                    .to_string_lossy()
                    .to_string();
                if kind.is_dir() && matches!(raw_name.trim_matches(['/', '\\']), "" | ".") {
                    continue;
                }
                let safe = safe_relative(&raw_name, params.policy.max_nesting_depth)?;
                if !seen_paths.insert(entry_key(&safe)) {
                    return Err(format!("duplicate archive path: {raw_name}"));
                }
                if conflicts.check_and_record(&safe, kind.is_dir()) {
                    eprintln!(
                        "[ARCHIVE_CONFLICT_SKIPPED] file/dir collision skipped in TAR: {raw_name}"
                    );
                    continue;
                }
                let target = staging.join(&safe);
                if kind.is_dir() {
                    fs::create_dir_all(long_path(&target)).map_err(|e| e.to_string())?;
                    continue;
                }
                let mtime = entry
                    .header()
                    .mtime()
                    .ok()
                    .filter(|&s| s > 0)
                    .map(|s| UNIX_EPOCH + Duration::from_secs(s));
                let unix_mode = entry.header().mode().ok();
                let size_hint = entry.size();
                budget.add_file().map_err(|e| e.to_string())?;
                read_small_or_stream(
                    &mut entry,
                    &target,
                    size_hint,
                    &mut budget,
                    &pool,
                    mtime,
                    unix_mode,
                    origin_mark.as_deref(),
                    &mark_disabled,
                    progress.as_deref(),
                )?;

                if format != ArchiveFormat::Tar && budget.bytes > ratio_byte_cap {
                    return Err(format!("compression-ratio limit exceeded: {raw_name}"));
                }
                if budget.bytes.saturating_sub(last_space_check) >= 16 * 1024 * 1024 {
                    last_space_check = budget.bytes;
                    let effective_free =
                        fs2_free(&root).ok().map(|f| f.saturating_add(budget.bytes));
                    check_output_budget(budget.bytes, effective_free, &params.policy, &root)?;
                }
            }
            Ok(())
        })();
        if let Err(err) = loop_res {
            pool.abandon();
            drop(pool);
            return Err(err);
        }
        pool.finish()?;
        let effective_free = fs2_free(&root).ok().map(|f| f.saturating_add(budget.bytes));
        check_output_budget(budget.bytes, effective_free, &params.policy, &root)?;
        let outcome = promote(
            path,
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

/// Single-pass extractor for standalone `.gz`, `.xz`, `.bz2`, and `.zst` files.
pub fn extract_single_compressed(
    params: &ArchiveParams,
    format: ArchiveFormat,
    cancel: Arc<AtomicBool>,
    output: &Path,
) -> Result<ExtractResult, String> {
    let path = Path::new(&params.path);
    let root = space_root(params, path);
    check_output_budget(0, fs2_free(&root).ok(), &params.policy, &root)?;
    let source_bytes = source_len(path).unwrap_or(0).max(1);
    let ratio_byte_cap = if params.policy.max_compression_ratio > 0 {
        source_bytes.saturating_mul(params.policy.max_compression_ratio)
    } else {
        u64::MAX
    };

    let staging = prepare_staging(output, params.job_id.as_deref().unwrap_or("job"))?;
    let result = (|| {
        let name = single_output_name(path, format);
        let safe = safe_relative(&name, params.policy.max_nesting_depth)?;
        let target = staging.join(safe);
        let mut input = open_stream(format, path)?;
        let mut file = {
            let _io = IoPriority::raise();
            open_staged_file(&target, 0).map_err(|e| format!("create output: {e}"))?
        };
        let mut budget = Budget {
            bytes: 0,
            files: 0,
            max_bytes: params.policy.max_output_bytes.min(ratio_byte_cap),
            max_files: params.policy.max_file_count,
            cancel,
        };
        budget.add_file().map_err(|e| e.to_string())?;
        let origin_mark = read_origin_mark(path);
        let mark_disabled = AtomicBool::new(false);
        copy_limited(&mut *input, &mut file, &mut budget)
            .map_err(|e| format!("read {}: {e}", format.as_str()))?;
        finalize_staged_file(
            &target,
            &file,
            None,
            None,
            origin_mark.as_deref(),
            &mark_disabled,
        );
        {
            let _io = IoPriority::raise();
            drop(file);
        }
        let effective_free = fs2_free(&root).ok().map(|f| f.saturating_add(budget.bytes));
        check_output_budget(budget.bytes, effective_free, &params.policy, &root)?;
        let outcome = promote(
            path,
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

/// External 7-Zip fallback for legacy/unsupported RAR/7z/ZIP edge cases (RAR 1.3/1.4,
/// custom RarVM programs, RAR 1.5/2.0 encryption, or dictionaries exceeding local RAM).
pub fn extract_external(
    params: &ArchiveParams,
    summary: &ArchiveSummary,
    cancel: Arc<AtomicBool>,
    output: &Path,
) -> Result<ExtractResult, String> {
    let pw = params.resolved_password();
    if summary.encrypted && pw.is_none() {
        return Err(PASSWORD_REQUIRED.into());
    }
    let path = Path::new(&params.path);
    let staging = prepare_staging(output, params.job_id.as_deref().unwrap_or("job"))?;
    let result = (|| {
        let mut budget = Budget {
            bytes: 0,
            files: 0,
            max_bytes: summary.expanded_bytes.min(params.policy.max_output_bytes),
            max_files: params.policy.max_file_count,
            cancel,
        };
        rar_external::extract(path, &staging, pw, &budget.cancel)?;
        for entry in &summary.entries {
            if !entry.directory {
                safe_relative(&entry.path, params.policy.max_nesting_depth)?;
                budget.add_file().map_err(|e| e.to_string())?;
                budget.bytes = budget.bytes.saturating_add(entry.size);
            }
        }
        if budget.bytes > budget.max_bytes {
            return Err("archive output-size limit exceeded".into());
        }
        let outcome = promote(path, &staging, output, PromoteMode::External)?;
        Ok(ExtractResult::completed(output, &budget, outcome))
    })();
    if result.is_err() {
        remove_staging(&staging);
    }
    result
}

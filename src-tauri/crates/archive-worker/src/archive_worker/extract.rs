//! Archive extractors: ZIP, 7z, single-pass TAR/compressed-TAR, single compressed files, and RAR.
//!
//! All extractors write exclusively into a staging directory, enforce `ArchivePolicy` + `Budget`,
//! use `ParWriter` for small files (<= 4 MiB) with `IoPriority::raise()` guards, support zero-copy
//! `VolumeReader` split archives, and promote atomically on completion.

use sevenz_rust2::{Archive as SevenZArchive, ArchiveReader};
use std::collections::HashSet;
use std::fs;
use std::io::{self, BufReader, Read, Write};
use std::path::Path;
use std::sync::{atomic::AtomicBool, Arc};
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use tar::Archive as TarArchive;
use zip::result::ZipError;
use zip::ZipArchive;

use super::formats::{
    decode_zip_name, map_7z_error, open_stream, single_output_name, sz_is_encrypted, sz_password,
    ArchiveFormat,
};
use super::parwrite::{
    open_staged_file, threads_for_path, IoPriority, ParWriter, SMALL_FILE_THRESHOLD,
};
use super::rar_external;
use super::rarchive_backend;
use super::sanitize::{entry_key, is_sevenz_reparse_point, long_path, safe_relative, PathConflictTracker};
use super::staging::{
    check_output_budget, copy_limited, fs2_free, prepare_staging, promote, remove_staging,
    space_root, ArchiveParams, ArchiveSummary, Budget, ExtractResult, ProgressReporter,
    PASSWORD_REQUIRED, WRONG_PASSWORD,
};
use super::volume::{open_source, source_len};

/// Reads up to `SMALL_FILE_THRESHOLD` bytes into memory while enforcing `budget`.
/// Returns `Ok(Some(bytes))` if EOF was reached within the threshold, or `Ok(None)` if the
/// stream exceeded the threshold (having written the prefix + remainder directly to `target`).
fn read_small_or_stream<R: Read + ?Sized>(
    reader: &mut R,
    target: &Path,
    size_hint: u64,
    budget: &mut Budget,
    pool: &ParWriter,
    mtime: Option<SystemTime>,
    progress: Option<&ProgressReporter>,
) -> Result<(), (bool, String)> {
    // Returns Err((read_failed, message)) so encrypted readers can map ZipCrypto/7z read errors.
    if size_hint <= SMALL_FILE_THRESHOLD {
        let cap = (size_hint as usize).min(SMALL_FILE_THRESHOLD as usize);
        let mut data = Vec::with_capacity(cap);
        let mut buf = [0u8; 64 * 1024];
        let mut spilled = false;
        loop {
            budget.check().map_err(|e| (false, e.to_string()))?;
            let n = reader.read(&mut buf).map_err(|e| (true, e.to_string()))?;
            if n == 0 {
                break;
            }
            budget
                .add_bytes(n as u64)
                .map_err(|e| (false, e.to_string()))?;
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
            pool.submit(target.to_path_buf(), data, mtime)
                .map_err(|e| (false, e))?;
            return Ok(());
        }
        // Entry lied about its size and exceeded SMALL_FILE_THRESHOLD: spill directly to disk.
        let _io = IoPriority::raise();
        if let Some(parent) = target.parent() {
            fs::create_dir_all(long_path(parent)).map_err(|e| (false, e.to_string()))?;
        }
        let mut file = open_staged_file(target, size_hint)
            .map_err(|e| (false, e.to_string()))?;
        file.write_all(&data).map_err(|e| (false, e.to_string()))?;
        drop(data);
        copy_limited_checked(reader, &mut file, budget, progress)?;
        if let Some(t) = mtime {
            let _ = file.set_modified(t);
        }
        return Ok(());
    }

    let _io = IoPriority::raise();
    if let Some(parent) = target.parent() {
        fs::create_dir_all(long_path(parent)).map_err(|e| (false, e.to_string()))?;
    }
    let mut file = open_staged_file(target, size_hint)
        .map_err(|e| (false, e.to_string()))?;
    copy_limited_checked(reader, &mut file, budget, progress)?;
    if let Some(t) = mtime {
        let _ = file.set_modified(t);
    }
    Ok(())
}

fn copy_limited_checked<R: Read + ?Sized, W: Write>(
    reader: &mut R,
    writer: &mut W,
    budget: &mut Budget,
    progress: Option<&ProgressReporter>,
) -> Result<(), (bool, String)> {
    let mut buffer = vec![0u8; 1024 * 1024];
    loop {
        budget.check().map_err(|e| (false, e.to_string()))?;
        let count = reader.read(&mut buffer).map_err(|e| (true, e.to_string()))?;
        if count == 0 {
            break;
        }
        budget
            .add_bytes(count as u64)
            .map_err(|e| (false, e.to_string()))?;
        if let Some(rep) = progress {
            rep.report(budget.bytes, budget.files, false);
        }
        writer
            .write_all(&buffer[..count])
            .map_err(|e| (false, e.to_string()))?;
    }
    Ok(())
}

fn zip_open<'a, R: Read + io::Seek>(
    archive: &'a mut ZipArchive<R>,
    index: usize,
    password: Option<&[u8]>,
) -> Result<zip::read::ZipFile<'a, R>, String> {
    let res = match password {
        Some(pw) => archive.by_index_decrypt(index, pw),
        None => archive.by_index(index),
    };
    res.map_err(|err| match err {
        ZipError::InvalidPassword => WRONG_PASSWORD.into(),
        ZipError::UnsupportedArchive(msg) if msg == ZipError::PASSWORD_REQUIRED => {
            PASSWORD_REQUIRED.into()
        }
        other => other.to_string(),
    })
}

pub fn extract_zip(
    params: &ArchiveParams,
    summary: &ArchiveSummary,
    cancel: Arc<AtomicBool>,
    output: &Path,
    progress: Option<Arc<ProgressReporter>>,
) -> Result<ExtractResult, String> {
    let pw_str = params.resolved_password();
    if summary.encrypted && pw_str.is_none() {
        return Err(PASSWORD_REQUIRED.into());
    }
    if let Some(mut archive) = rarchive_backend::open_rarchive(Path::new(&params.path), pw_str)? {
        return rarchive_backend::extract(
            &mut archive,
            ArchiveFormat::Zip,
            params,
            summary,
            cancel,
            output,
            progress,
        );
    }
    if let Some(rep) = &progress {
        rep.report(0, 0, true);
    }
    let pw = pw_str.map(str::as_bytes);
    let src = open_source(Path::new(&params.path)).map_err(|e| e.to_string())?;
    let mut archive = ZipArchive::new(BufReader::new(src)).map_err(|e| e.to_string())?;

    // Up-front password verification before creating staging or writing any file.
    if summary.encrypted {
        for index in 0..archive.len() {
            let is_enc_file = {
                let raw = archive.by_index_raw(index).map_err(|e| e.to_string())?;
                raw.encrypted() && !raw.is_dir()
            };
            if is_enc_file {
                let mut probe = zip_open(&mut archive, index, pw)?;
                let mut buf = [0u8; 4096];
                probe.read(&mut buf).map_err(|_| WRONG_PASSWORD.to_string())?;
                break;
            }
        }
    }

    let staging = prepare_staging(output, params.job_id.as_deref().unwrap_or("job"))?;
    let result = (|| {
        let mut budget = Budget {
            bytes: 0,
            files: 0,
            max_bytes: summary.expanded_bytes.min(params.policy.max_output_bytes),
            max_files: params.policy.max_file_count,
            cancel: cancel.clone(),
        };
        let pool = ParWriter::new(threads_for_path(&staging), cancel);
        let mut conflicts = PathConflictTracker::default();
        let loop_res = (|| -> Result<(), String> {
            for index in 0..archive.len() {
                budget.check().map_err(|e| e.to_string())?;
                pool.check()?;
                let mut entry = zip_open(&mut archive, index, pw)?;
                let name = decode_zip_name(&entry)?;
                let safe = safe_relative(&name, params.policy.max_nesting_depth)?;
                if conflicts.check_and_record(&safe, entry.is_dir()) {
                    eprintln!("[ARCHIVE_CONFLICT_SKIPPED] file/dir collision skipped in ZIP: {name}");
                    continue;
                }
                let target = staging.join(safe);
                if entry.is_symlink() || entry.unix_mode().unwrap_or(0) & 0o170000 == 0o120000 {
                    return Err(format!("symlink archive entry rejected: {name}"));
                }
                if entry.is_dir() {
                    fs::create_dir_all(long_path(&target)).map_err(|e| e.to_string())?;
                    continue;
                }
                let encrypted = entry.encrypted();
                let size_hint = entry.size();
                budget.add_file().map_err(|e| e.to_string())?;
                if let Err((read_failed, err)) =
                    read_small_or_stream(&mut entry, &target, size_hint, &mut budget, &pool, None, progress.as_deref())
                {
                    // ZipCrypto's 1-byte check lets 1 in 256 wrong passwords pass header check;
                    // the subsequent CRC/stream read failure indicates a wrong password.
                    if encrypted && read_failed {
                        return Err(WRONG_PASSWORD.into());
                    }
                    return Err(err);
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
        let outcome = promote(Path::new(&params.path), &staging, output)?;
        Ok(ExtractResult::completed(output, &budget, outcome))
    })();
    if result.is_err() {
        remove_staging(&staging);
    }
    result
}

pub fn extract_sevenz(
    params: &ArchiveParams,
    summary: &ArchiveSummary,
    cancel: Arc<AtomicBool>,
    output: &Path,
    progress: Option<Arc<ProgressReporter>>,
) -> Result<ExtractResult, String> {
    let pw_str = params.resolved_password();
    if summary.encrypted && pw_str.is_none() {
        return Err(PASSWORD_REQUIRED.into());
    }
    let path = Path::new(&params.path);
    if let Some(mut archive) = rarchive_backend::open_rarchive(path, pw_str)? {
        return rarchive_backend::extract(
            &mut archive,
            ArchiveFormat::SevenZ,
            params,
            summary,
            cancel,
            output,
            progress,
        );
    }
    if let Some(rep) = &progress {
        rep.report(0, 0, true);
    }
    let mut header_src = BufReader::new(open_source(path).map_err(|e| e.to_string())?);
    let archive = SevenZArchive::read(&mut header_src, &sz_password(pw_str))
        .map_err(|e| map_7z_error(e, pw_str))?;
    let encrypted = sz_is_encrypted(&archive);
    if encrypted && pw_str.is_none() {
        return Err(PASSWORD_REQUIRED.into());
    }
    let mut reader = ArchiveReader::from_archive(
        archive,
        open_source(path).map_err(|e| e.to_string())?,
        sz_password(pw_str),
    );

    let staging = prepare_staging(output, params.job_id.as_deref().unwrap_or("job"))?;
    let result = (|| {
        let mut budget = Budget {
            bytes: 0,
            files: 0,
            max_bytes: summary.expanded_bytes.min(params.policy.max_output_bytes),
            max_files: params.policy.max_file_count,
            cancel: cancel.clone(),
        };
        let pool = ParWriter::new(threads_for_path(&staging), cancel);
        let mut failure: Option<String> = None;
        let mut conflicts = PathConflictTracker::default();
        let res = reader.for_each_entries(|entry, input| {
            let step = (|| -> Result<(), String> {
                if entry.is_anti_item {
                    return Ok(());
                }
                budget.check().map_err(|e| e.to_string())?;
                pool.check()?;
                if is_sevenz_reparse_point(entry) {
                    return Err(format!("symlink archive entry rejected: {}", entry.name));
                }
                let safe = safe_relative(&entry.name, params.policy.max_nesting_depth)?;
                if conflicts.check_and_record(&safe, entry.is_directory) {
                    eprintln!("[ARCHIVE_CONFLICT_SKIPPED] file/dir collision skipped in 7z: {}", entry.name);
                    return Ok(());
                }
                let target = staging.join(safe);
                if entry.is_directory {
                    fs::create_dir_all(long_path(&target)).map_err(|e| e.to_string())?;
                    return Ok(());
                }
                let mtime = if entry.has_last_modified_date {
                    let ticks: u64 = entry.last_modified_date.into();
                    (ticks > 0).then(|| SystemTime::from(entry.last_modified_date))
                } else {
                    None
                };
                budget.add_file().map_err(|e| e.to_string())?;
                if let Err((read_failed, err)) =
                    read_small_or_stream(input, &target, entry.size, &mut budget, &pool, mtime, progress.as_deref())
                {
                    if encrypted && read_failed {
                        return Err(WRONG_PASSWORD.into());
                    }
                    return Err(err);
                }
                Ok(())
            })();
            match step {
                Ok(()) => Ok(true),
                Err(err) => {
                    failure = Some(err);
                    Ok(false)
                }
            }
        });
        if let Some(err) = failure {
            pool.abandon();
            drop(pool);
            return Err(err);
        }
        if let Err(err) = res {
            pool.abandon();
            drop(pool);
            return Err(map_7z_error(err, pw_str));
        }
        pool.finish()?;
        let outcome = promote(Path::new(&params.path), &staging, output)?;
        Ok(ExtractResult::completed(output, &budget, outcome))
    })();
    if result.is_err() {
        remove_staging(&staging);
    }
    result
}

/// Single-pass TAR / compressed-TAR extraction (no pre-scan double decompression).
/// Enforces every `ArchivePolicy` limit live while streaming into staging + `ParWriter`.
pub fn extract_tar(
    params: &ArchiveParams,
    format: ArchiveFormat,
    cancel: Arc<AtomicBool>,
    output: &Path,
    progress: Option<Arc<ProgressReporter>>,
) -> Result<ExtractResult, String> {
    let path = Path::new(&params.path);
    let root = space_root(params, path);
    // Check baseline minimum free space before opening staging.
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
        let pool = ParWriter::new(threads_for_path(&staging), cancel);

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
                    eprintln!("[ARCHIVE_CONFLICT_SKIPPED] file/dir collision skipped in TAR: {raw_name}");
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
                let size_hint = entry.size();
                budget.add_file().map_err(|e| e.to_string())?;
                read_small_or_stream(&mut entry, &target, size_hint, &mut budget, &pool, mtime, progress.as_deref())
                    .map_err(|(_, err)| err)?;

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
        let outcome = promote(Path::new(&params.path), &staging, output)?;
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
        copy_limited(&mut *input, &mut file, &mut budget)
            .map_err(|e| format!("read {}: {e}", format.as_str()))?;
        {
            let _io = IoPriority::raise();
            drop(file);
        }
        let effective_free = fs2_free(&root).ok().map(|f| f.saturating_add(budget.bytes));
        check_output_budget(budget.bytes, effective_free, &params.policy, &root)?;
        let outcome = promote(Path::new(&params.path), &staging, output)?;
        Ok(ExtractResult::completed(output, &budget, outcome))
    })();
    if result.is_err() {
        remove_staging(&staging);
    }
    result
}

pub fn extract_rar(
    params: &ArchiveParams,
    summary: &ArchiveSummary,
    cancel: Arc<AtomicBool>,
    output: &Path,
    progress: Option<Arc<ProgressReporter>>,
) -> Result<ExtractResult, String> {
    let pw = params.resolved_password();
    if summary.encrypted && pw.is_none() {
        return Err(PASSWORD_REQUIRED.into());
    }
    let path = Path::new(&params.path);
    if let Some(mut archive) = rarchive_backend::open_rarchive(path, pw)? {
        return rarchive_backend::extract(
            &mut archive,
            ArchiveFormat::Rar,
            params,
            summary,
            cancel,
            output,
            progress,
        );
    }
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
        let outcome = promote(Path::new(&params.path), &staging, output)?;
        Ok(ExtractResult::completed(output, &budget, outcome))
    })();
    if result.is_err() {
        remove_staging(&staging);
    }
    result
}

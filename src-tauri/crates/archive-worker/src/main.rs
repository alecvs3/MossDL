//! Sandboxed archive worker.
//!
//! The worker is intentionally a separate process. It performs metadata
//! preflight before extraction, writes only to a staging directory, and
//! atomically promotes successful output. RAR 1.5–5/7, 7z, and ZIP use
//! the pure-Rust parallel `rarchive` backend (`archive_worker/rarchive_backend.rs`)
//! with drive-aware conditional `ParWriter` + preallocation, keeping `rar_external`
//! (`7z.exe`), `zip`, and `sevenz-rust2` as automatic fallbacks for edge cases.

mod archive_worker;

use archive_worker::extract::{
    extract_rar, extract_sevenz, extract_single_compressed, extract_tar, extract_zip,
};
use archive_worker::formats::{format_for, list_entries, list_entries_for_format, ArchiveFormat};
use archive_worker::par2;
use archive_worker::rar_external;
use archive_worker::rarchive_backend;
use archive_worker::staging::{
    safe_job_id, space_root, validate_entries, write_completion_sentinel, ArchiveParams,
    ArchiveSummary, ProgressReporter, NO_SPACE, PASSWORD_REQUIRED, WRONG_PASSWORD,
};
use archive_worker::zip_verify;
use serde::{Deserialize, Serialize};
use std::fs;
use std::io::{self, BufRead, Write};
use std::path::{Path, PathBuf};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc, Mutex,
};

#[derive(Debug, Deserialize)]
struct RpcRequest {
    id: serde_json::Value,
    method: String,
    params: serde_json::Value,
}

#[derive(Debug, Serialize)]
struct RpcResponse {
    jsonrpc: &'static str,
    id: serde_json::Value,
    result: Option<serde_json::Value>,
    error: Option<RpcError>,
}

#[derive(Debug, Serialize)]
struct RpcError {
    code: &'static str,
    message: String,
}

fn dispatch_extract(
    format: ArchiveFormat,
    params: &ArchiveParams,
    cancel: Arc<AtomicBool>,
    output: &Path,
    rpc_out: Option<Arc<Mutex<io::Stdout>>>,
) -> Result<archive_worker::staging::ExtractResult, String> {
    let job_id = params.job_id.clone().unwrap_or_else(|| "job".into());
    if format.is_tar() {
        let progress = rpc_out.map(|o| ProgressReporter::new(o, job_id, 0, 0));
        return extract_tar(params, format, cancel, output, progress);
    }
    if format.is_single_compressed() {
        return extract_single_compressed(params, format, cancel, output);
    }
    // Single-open fast path for rarchive-supported RAR/7z/ZIP: avoids opening the archive
    // and deriving PBKDF2 header keys twice between preflight and extraction.
    let path = Path::new(&params.path);
    let pw = params.resolved_password();
    if matches!(format, ArchiveFormat::Rar | ArchiveFormat::SevenZ | ArchiveFormat::Zip) {
        if let Some(mut archive) = rarchive_backend::open_rarchive(path, pw)? {
            let entries = rarchive_backend::list_entries(&archive, format)?;
            let expanded = validate_entries(&entries, &params.policy, &space_root(params, path))?;
            let total_files = entries.iter().filter(|e| !e.directory).count() as u64;
            let summary = ArchiveSummary {
                format: format.as_str().into(),
                encrypted: entries.iter().any(|entry| entry.encrypted),
                entries,
                expanded_bytes: expanded,
            };
            let started = std::time::Instant::now();
            eprintln!(
                "{}",
                serde_json::json!({
                    "subsystem": "archive:extract",
                    "event": "start",
                    "backend": "rarchive",
                    "format": format.as_str(),
                    "job_id": job_id,
                    "files": total_files,
                    "expanded_bytes": expanded,
                })
            );
            let progress = rpc_out.map(|o| ProgressReporter::new(o, job_id.clone(), expanded, total_files));
            let res = rarchive_backend::extract(
                &mut archive,
                format,
                params,
                &summary,
                cancel,
                output,
                progress,
            );
            let dur_ms = (started.elapsed().as_secs_f64() * 1000.0).round();
            if let Ok(ref ok) = res {
                eprintln!(
                    "{}",
                    serde_json::json!({
                        "subsystem": "archive:extract",
                        "event": "done",
                        "backend": "rarchive",
                        "format": format.as_str(),
                        "job_id": job_id,
                        "bytes": ok.bytes,
                        "duration_ms": dur_ms,
                    })
                );
            }
            return res;
        }
        eprintln!(
            "{}",
            serde_json::json!({
                "subsystem": "archive:extract",
                "event": "fallback",
                "from": "rarchive",
                "reason": "unsupported_format_or_codec",
                "format": format.as_str(),
                "job_id": job_id,
            })
        );
    }
    let started = std::time::Instant::now();
    let summary = list_entries_for_format(params, format)?;
    let total_files = summary.entries.iter().filter(|e| !e.directory).count() as u64;
    let progress = rpc_out.map(|o| {
        ProgressReporter::new(o, job_id.clone(), summary.expanded_bytes, total_files)
    });
    let res = match format {
        ArchiveFormat::Rar => extract_rar(params, &summary, cancel, output, progress),
        ArchiveFormat::Zip => extract_zip(params, &summary, cancel, output, progress),
        ArchiveFormat::SevenZ => extract_sevenz(params, &summary, cancel, output, progress),
        _ => Err("unsupported archive format".into()),
    };
    if let Ok(ref ok) = res {
        eprintln!(
            "{}",
            serde_json::json!({
                "subsystem": "archive:extract",
                "event": "done",
                "backend": "fallback",
                "format": format.as_str(),
                "job_id": job_id,
                "bytes": ok.bytes,
                "duration_ms": (started.elapsed().as_secs_f64() * 1000.0).round(),
            })
        );
    }
    res
}

#[cfg(test)]
fn archive_operation(
    method: &str,
    params: ArchiveParams,
    cancel: Arc<AtomicBool>,
) -> Result<serde_json::Value, String> {
    archive_operation_with_output(method, params, cancel, None)
}

fn archive_operation_with_output(
    method: &str,
    params: ArchiveParams,
    cancel: Arc<AtomicBool>,
    rpc_out: Option<Arc<Mutex<io::Stdout>>>,
) -> Result<serde_json::Value, String> {
    let path = Path::new(&params.path);
    if !path.is_file() {
        return Err("archive path is not a regular file".into());
    }
    if method == "repair" {
        // Before format detection: the damage may be in the header.
        let job_id = params.job_id.clone().unwrap_or_else(|| "repair".into());
        let report = par2::repair(path, &cancel, |total| {
            rpc_out.map(|out| ProgressReporter::new(out, job_id, total, 0))
        })?;
        return serde_json::to_value(report).map_err(|e| e.to_string());
    }
    let format = format_for(path)?;
    match method {
        "probe" | "list" => {
            let summary = list_entries(&params)?;
            serde_json::to_value(summary).map_err(|e| e.to_string())
        }
        "test" => {
            let low = path.to_string_lossy().to_ascii_lowercase();
            let is_single_zip = matches!(format, ArchiveFormat::Zip)
                && !low.ends_with(".001")
                && !low.ends_with(".z01");
            if is_single_zip {
                let pw = params.resolved_password().map(|s| s.as_bytes());
                let report = zip_verify::verify_zip_with_spans(path, pw)?;
                return serde_json::to_value(report).map_err(|e| e.to_string());
            }
            let job_id = safe_job_id(params.job_id.as_deref().unwrap_or("test"));
            let temporary = std::env::temp_dir().join(format!("transfer-archive-test-{job_id}"));
            if temporary.exists() {
                fs::remove_dir_all(&temporary).map_err(|e| e.to_string())?;
            }
            let result = dispatch_extract(format, &params, cancel, &temporary, None);
            let _ = fs::remove_dir_all(&temporary);
            let result = result?;
            Ok(serde_json::json!({
                "format": format.as_str(),
                "valid": true,
                "expanded_bytes": result.bytes,
            }))
        }
        "extract" => {
            let output = PathBuf::from(
                params
                    .output_directory
                    .as_ref()
                    .ok_or("output_directory is required for extract")?,
            );
            if output.as_os_str().is_empty() {
                return Err("empty output_directory".into());
            }
            let mut result = dispatch_extract(format, &params, cancel, &output, rpc_out)?;
            // Sentinel is written only after promote succeeded and staging is
            // gone, so its presence proves the payload is complete on disk.
            if let Some(job_id) = params.job_id.as_deref() {
                let sentinel = write_completion_sentinel(&output, job_id)?;
                result.sentinel_path = Some(sentinel.display().to_string());
            }
            result.status = "completed".into();
            serde_json::to_value(result).map_err(|e| e.to_string())
        }
        _ => Err(format!("unknown archive method: {method}")),
    }
}

fn response_ok(id: serde_json::Value, result: serde_json::Value) -> RpcResponse {
    RpcResponse {
        jsonrpc: "2.0",
        id,
        result: Some(result),
        error: None,
    }
}

fn response_err(id: serde_json::Value, message: String) -> RpcResponse {
    let code = if message.starts_with(NO_SPACE) {
        "ARCHIVE_NO_SPACE"
    } else if message.starts_with(WRONG_PASSWORD) {
        "ARCHIVE_WRONG_PASSWORD"
    } else if message.starts_with(PASSWORD_REQUIRED) {
        "ARCHIVE_PASSWORD_REQUIRED"
    } else {
        "ARCHIVE_FAILED"
    };
    RpcResponse {
        jsonrpc: "2.0",
        id,
        result: None,
        error: Some(RpcError { code, message }),
    }
}

fn main() {
    if std::env::args_os().nth(1).as_deref() == Some(std::ffi::OsStr::new("--seven-zip-path")) {
        println!("{}", serde_json::json!(rar_external::seven_zip()));
        return;
    }
    let stdin = io::stdin();
    let output = Arc::new(Mutex::new(io::stdout()));
    let cancellations: Arc<Mutex<std::collections::HashMap<String, Arc<AtomicBool>>>> =
        Arc::new(Mutex::new(std::collections::HashMap::new()));
    let mut jobs = Vec::new();
    for line in stdin.lock().lines() {
        let request = match line
            .ok()
            .and_then(|value| serde_json::from_str::<RpcRequest>(&value).ok())
        {
            Some(request) => request,
            None => continue,
        };
        if request.method == "cancel" {
            let job_id = request
                .params
                .get("job_id")
                .and_then(|v| v.as_str())
                .unwrap_or_default()
                .to_string();
            let canceled = cancellations
                .lock()
                .ok()
                .and_then(|map| map.get(&job_id).cloned())
                .map(|flag| {
                    flag.store(true, Ordering::Relaxed);
                    true
                })
                .unwrap_or(false);
            let response = response_ok(request.id, serde_json::json!({"canceled": canceled}));
            if let Ok(mut writer) = output.lock() {
                writeln!(writer, "{}", serde_json::to_string(&response).unwrap()).ok();
                writer.flush().ok();
            }
            continue;
        }
        let params = match serde_json::from_value::<ArchiveParams>(request.params) {
            Ok(params) => params,
            Err(error) => {
                let response = response_err(request.id, format!("invalid params: {error}"));
                if let Ok(mut writer) = output.lock() {
                    writeln!(writer, "{}", serde_json::to_string(&response).unwrap()).ok();
                }
                continue;
            }
        };
        let job_id = params
            .job_id
            .clone()
            .unwrap_or_else(|| request.id.to_string());
        let cancel = Arc::new(AtomicBool::new(false));
        if let Ok(mut map) = cancellations.lock() {
            map.insert(job_id.clone(), cancel.clone());
        }
        let output_clone = output.clone();
        let cancellations_clone = cancellations.clone();
        jobs.push(std::thread::spawn(move || {
            let response = match archive_operation_with_output(
                &request.method,
                params,
                cancel,
                Some(output_clone.clone()),
            ) {
                Ok(result) => response_ok(request.id, result),
                Err(error) => response_err(request.id, error),
            };
            if let Ok(mut writer) = output_clone.lock() {
                writeln!(writer, "{}", serde_json::to_string(&response).unwrap()).ok();
                writer.flush().ok();
            }
            if let Ok(mut map) = cancellations_clone.lock() {
                map.remove(&job_id);
            }
        }));
    }
    for job in jobs {
        let _ = job.join();
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use archive_worker::staging::{check_output_budget, space_root, ArchivePolicy};
    use flate2::write::GzEncoder;
    use flate2::Compression;
    use std::io::Write;
    use zip::write::SimpleFileOptions;
    use zip::ZipWriter;

    fn test_policy() -> ArchivePolicy {
        ArchivePolicy {
            max_output_bytes: 500 * 1024 * 1024 * 1024,
            minimum_free_space: 0,
            ..ArchivePolicy::default()
        }
    }

    fn temp_dir(label: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "mossdl-aw-test-{label}-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn params_for(path: &Path, out: &Path, password: Option<&str>) -> ArchiveParams {
        ArchiveParams {
            path: path.display().to_string(),
            output_directory: Some(out.display().to_string()),
            password_ref: None,
            password: password.map(str::to_string),
            job_id: Some("job1".into()),
            no_external: false,
            policy: test_policy(),
        }
    }

    #[test]
    fn a_full_disk_says_how_much_space_is_needed() {
        let gib = 1024 * 1024 * 1024;
        let policy = ArchivePolicy {
            minimum_free_space: 256 * 1024 * 1024,
            ..test_policy()
        };
        let error =
            check_output_budget(44 * gib, Some(12 * gib), &policy, Path::new(r"N:\dl")).unwrap_err();
        assert!(error.starts_with(NO_SPACE), "{error}");
        assert!(
            error.contains("44.0 GB")
                && error.contains("55.0 GB")
                && error.contains("12.0 GB available"),
            "{error}"
        );
        let response = response_err(serde_json::Value::from(1), error);
        assert_eq!(response.error.unwrap().code, "ARCHIVE_NO_SPACE");
    }

    #[test]
    fn the_output_limit_is_reported_separately_from_disk_space() {
        let gib = 1024 * 1024 * 1024;
        let error =
            check_output_budget(600 * gib, Some(4000 * gib), &test_policy(), Path::new("."))
                .unwrap_err();
        assert!(error.contains("over the 500.0 GB output limit"), "{error}");
        assert_eq!(
            response_err(serde_json::Value::from(1), error)
                .error
                .unwrap()
                .code,
            "ARCHIVE_FAILED"
        );
    }

    #[test]
    fn room_to_spare_passes_and_unknown_space_is_not_guessed() {
        let gib = 1024 * 1024 * 1024;
        assert!(check_output_budget(10 * gib, Some(13 * gib), &test_policy(), Path::new(".")).is_ok());
        assert!(check_output_budget(10 * gib, None, &test_policy(), Path::new(".")).is_ok());
    }

    #[test]
    fn space_is_measured_beside_the_output_not_the_archive() {
        let temp = std::env::temp_dir();
        let params = ArchiveParams {
            path: "Z:/nowhere/a.part1.rar".into(),
            output_directory: Some(
                temp.join("missing-a")
                    .join("missing-b")
                    .display()
                    .to_string(),
            ),
            password_ref: None,
            password: None,
            job_id: None,
            no_external: false,
            policy: test_policy(),
        };
        assert_eq!(space_root(&params, Path::new("Z:/nowhere/a.part1.rar")), temp);
    }

    #[test]
    fn password_error_codes_are_distinct() {
        assert_eq!(
            response_err(serde_json::Value::from(1), PASSWORD_REQUIRED.into())
                .error
                .unwrap()
                .code,
            "ARCHIVE_PASSWORD_REQUIRED"
        );
        assert_eq!(
            response_err(serde_json::Value::from(1), WRONG_PASSWORD.into())
                .error
                .unwrap()
                .code,
            "ARCHIVE_WRONG_PASSWORD"
        );
    }

    #[test]
    fn zero_copy_split_zip_extracts_without_join() {
        let dir = temp_dir("split-zip");
        let mut raw = Vec::new();
        {
            let mut zw = ZipWriter::new(std::io::Cursor::new(&mut raw));
            zw.start_file("folder/hello.txt", SimpleFileOptions::default())
                .unwrap();
            zw.write_all(b"hello across split volumes!").unwrap();
            zw.start_file("second.bin", SimpleFileOptions::default())
                .unwrap();
            zw.write_all(&vec![0xAB; 4096]).unwrap();
            zw.finish().unwrap();
        }
        let split = raw.len() / 2;
        let p1 = dir.join("pack.zip.001");
        let p2 = dir.join("pack.zip.002");
        fs::write(&p1, &raw[..split]).unwrap();
        fs::write(&p2, &raw[split..]).unwrap();

        let out = dir.join("out");
        let res = archive_operation(
            "extract",
            params_for(&p1, &out, None),
            Arc::new(AtomicBool::new(false)),
        )
        .unwrap();
        assert_eq!(res["status"], "completed");
        assert_eq!(
            fs::read(out.join("folder/hello.txt")).unwrap(),
            b"hello across split volumes!"
        );
        assert_eq!(fs::read(out.join("second.bin")).unwrap(), vec![0xAB; 4096]);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn encrypted_zip_requires_and_verifies_password() {
        let dir = temp_dir("enc-zip");
        let zip_path = dir.join("secret.zip");
        {
            let file = fs::File::create(&zip_path).unwrap();
            let mut zw = ZipWriter::new(file);
            let opts = SimpleFileOptions::default()
                .with_aes_encryption(zip::AesMode::Aes256, "hunter2");
            zw.start_file("secret.txt", opts).unwrap();
            zw.write_all(b"top secret payload").unwrap();
            zw.finish().unwrap();
        }
        let out = dir.join("out");
        let err_missing = archive_operation(
            "extract",
            params_for(&zip_path, &out, None),
            Arc::new(AtomicBool::new(false)),
        )
        .unwrap_err();
        assert!(err_missing.starts_with(PASSWORD_REQUIRED), "{err_missing}");

        let err_wrong = archive_operation(
            "extract",
            params_for(&zip_path, &out, Some("wrongpw")),
            Arc::new(AtomicBool::new(false)),
        )
        .unwrap_err();
        assert!(err_wrong.starts_with(WRONG_PASSWORD), "{err_wrong}");

        let ok = archive_operation(
            "extract",
            params_for(&zip_path, &out, Some("hunter2")),
            Arc::new(AtomicBool::new(false)),
        )
        .unwrap();
        assert_eq!(ok["status"], "completed");
        assert_eq!(
            fs::read(out.join("secret.txt")).unwrap(),
            b"top secret payload"
        );
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn multi_member_gzip_and_tar_zst_and_tar_bz2_extract_cleanly() {
        let dir = temp_dir("formats");
        // Multi-member gzip
        let mgz_path = dir.join("multi.txt.gz");
        {
            let mut buf = Vec::new();
            let mut e1 = GzEncoder::new(&mut buf, Compression::default());
            e1.write_all(b"part one ").unwrap();
            e1.finish().unwrap();
            let mut e2 = GzEncoder::new(&mut buf, Compression::default());
            e2.write_all(b"part two").unwrap();
            e2.finish().unwrap();
            fs::write(&mgz_path, buf).unwrap();
        }
        let out_gz = dir.join("out_gz");
        archive_operation(
            "extract",
            params_for(&mgz_path, &out_gz, None),
            Arc::new(AtomicBool::new(false)),
        )
        .unwrap();
        assert_eq!(fs::read(out_gz.join("multi.txt")).unwrap(), b"part one part two");

        // Build an in-memory tar
        let mut tar_bytes = Vec::new();
        {
            let mut tb = tar::Builder::new(&mut tar_bytes);
            let data = b"compressed tar payload";
            let mut header = tar::Header::new_gnu();
            header.set_size(data.len() as u64);
            header.set_mode(0o644);
            header.set_cksum();
            tb.append_data(&mut header, "sub/file.txt", &data[..]).unwrap();
            tb.finish().unwrap();
        }

        // .tar.zst
        let tzst = dir.join("sample.tar.zst");
        {
            let mut enc = zstd::Encoder::new(fs::File::create(&tzst).unwrap(), 1).unwrap();
            enc.write_all(&tar_bytes).unwrap();
            enc.finish().unwrap();
        }
        let out_zst = dir.join("out_zst");
        archive_operation(
            "extract",
            params_for(&tzst, &out_zst, None),
            Arc::new(AtomicBool::new(false)),
        )
        .unwrap();
        assert_eq!(
            fs::read(out_zst.join("sub/file.txt")).unwrap(),
            b"compressed tar payload"
        );

        // .tar.bz2
        let tbz2 = dir.join("sample.tar.bz2");
        {
            let mut enc = bzip2::write::BzEncoder::new(
                fs::File::create(&tbz2).unwrap(),
                bzip2::Compression::fast(),
            );
            enc.write_all(&tar_bytes).unwrap();
            enc.finish().unwrap();
        }
        let out_bz2 = dir.join("out_bz2");
        archive_operation(
            "extract",
            params_for(&tbz2, &out_bz2, None),
            Arc::new(AtomicBool::new(false)),
        )
        .unwrap();
        assert_eq!(
            fs::read(out_bz2.join("sub/file.txt")).unwrap(),
            b"compressed tar payload"
        );

        let _ = fs::remove_dir_all(&dir);
    }

    /// Minimal RAR5 store-method fixture builder (no external WinRAR/7-Zip needed in CI).
    fn build_rar5_store(items: &[(&str, &[u8])]) -> Vec<u8> {
        fn vint(mut n: u64) -> Vec<u8> {
            let mut out = Vec::new();
            loop {
                let b = (n & 0x7f) as u8;
                n >>= 7;
                if n == 0 {
                    out.push(b);
                    return out;
                }
                out.push(b | 0x80);
            }
        }
        fn block(body: Vec<u8>, data: &[u8]) -> Vec<u8> {
            let mut sized = vint(body.len() as u64);
            sized.extend_from_slice(&body);
            let mut out = crc32fast::hash(&sized).to_le_bytes().to_vec();
            out.extend_from_slice(&sized);
            out.extend_from_slice(data);
            out
        }
        let mut out = b"Rar!\x1A\x07\x01\x00".to_vec();
        let mut main_body = vint(1);
        main_body.extend(vint(0));
        main_body.extend(vint(0));
        out.extend(block(main_body, &[]));
        for (name, data) in items {
            let mut body = vint(2);
            body.extend(vint(2)); // data area follows
            body.extend(vint(data.len() as u64));
            body.extend(vint(4)); // CRC32 present
            body.extend(vint(data.len() as u64));
            body.extend(vint(0)); // attributes
            body.extend_from_slice(&crc32fast::hash(data).to_le_bytes());
            body.extend(vint(0)); // store, v0
            body.extend(vint(0)); // host OS
            body.extend(vint(name.len() as u64));
            body.extend_from_slice(name.as_bytes());
            out.extend(block(body, data));
        }
        let mut end_body = vint(5);
        end_body.extend(vint(0));
        end_body.extend(vint(0));
        out.extend(block(end_body, &[]));
        out
    }

    #[test]
    fn pure_rust_rar5_extracts_and_enforces_path_safety() {
        let dir = temp_dir("rar5-pure");
        let rar_path = dir.join("sample.rar");
        fs::write(
            &rar_path,
            build_rar5_store(&[
                ("docs/readme.txt", b"pure rust rar5 works!"),
                ("bin/data.bin", &vec![0x5A; 8192]),
            ]),
        )
        .unwrap();

        let out = dir.join("out");
        let res = archive_operation(
            "extract",
            params_for(&rar_path, &out, None),
            Arc::new(AtomicBool::new(false)),
        )
        .unwrap();
        assert_eq!(res["status"], "completed");
        assert_eq!(res["files"], 2);
        assert_eq!(
            fs::read(out.join("docs/readme.txt")).unwrap(),
            b"pure rust rar5 works!"
        );
        assert_eq!(fs::read(out.join("bin/data.bin")).unwrap(), vec![0x5A; 8192]);

        // Traversal inside RAR5 must be rejected before writing anything.
        let evil_path = dir.join("evil.rar");
        fs::write(
            &evil_path,
            build_rar5_store(&[("../escape.txt", b"nope")]),
        )
        .unwrap();
        let evil_out = dir.join("evil_out");
        let err = archive_operation(
            "extract",
            params_for(&evil_path, &evil_out, None),
            Arc::new(AtomicBool::new(false)),
        )
        .unwrap_err();
        assert!(err.contains("traversal"), "{err}");
        assert!(!evil_out.exists());

        let _ = fs::remove_dir_all(&dir);
    }
}

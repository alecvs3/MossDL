//! RAR through the user's own 7-Zip.
//!
//! MossDL ships no RAR code: RARLAB's UnRAR source is freeware with a use
//! restriction, not open source, and 7-Zip's RAR decoder carries the same
//! restriction. An installed 7-Zip (free, 7-zip.org) does the work instead.
//! The worker's own rules still apply: limits are checked from the listing
//! before anything is written, extraction goes to a staging directory, every
//! extracted path is re-checked, and cancellation stops the extractor.

use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

use super::staging::{PASSWORD_REQUIRED, WRONG_PASSWORD};

#[cfg(windows)]
pub const MISSING: &str = "RAR archives need 7-Zip (free, from 7-zip.org). Install it, then retry the extraction.";
#[cfg(target_os = "macos")]
pub const MISSING: &str = "RAR archives need 7-Zip (`brew install sevenzip` or from 7-zip.org). Install it, then retry the extraction.";
#[cfg(all(not(windows), not(target_os = "macos")))]
pub const MISSING: &str = "RAR archives need 7-Zip (`7zz` or `7z` via your package manager or 7-zip.org). Install it, then retry the extraction.";

/// 7-Zip binary: MOSSDL_7ZIP, standard install folders (including Homebrew on macOS), then PATH.
pub fn seven_zip() -> Option<PathBuf> {
    if let Some(configured) = std::env::var_os("MOSSDL_7ZIP").map(PathBuf::from) {
        if configured.is_file() {
            return Some(configured);
        }
    }
    let mut candidates: Vec<PathBuf> = Vec::new();
    #[cfg(windows)]
    {
        for var in ["ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"] {
            if let Some(root) = std::env::var_os(var) {
                candidates.push(PathBuf::from(root).join("7-Zip").join("7z.exe"));
            }
        }
    }
    #[cfg(target_os = "macos")]
    if std::env::var_os("MOSSDL_7ZIP").is_none() {
        for dir in ["/opt/homebrew/bin", "/usr/local/bin"] {
            for bin in ["7zz", "7z", "7za"] {
                candidates.push(PathBuf::from(dir).join(bin));
            }
        }
    }
    if let Some(path) = std::env::var_os("PATH") {
        let names: &[&str] = if cfg!(windows) {
            &["7z.exe"]
        } else {
            &["7zz", "7z", "7za"]
        };
        for dir in std::env::split_paths(&path).filter(|dir| dir.is_absolute()) {
            for bin in names {
                candidates.push(dir.join(bin));
            }
        }
    }
    candidates.into_iter().find(|p| p.is_file())
}

fn command(tool: &Path) -> Command {
    let mut cmd = Command::new(tool);
    // Never prompt (for a password or an overwrite): no stdin, -y, -p style answers.
    cmd.stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(unix)]
    sanitize_host_env(&mut cmd);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    cmd
}

#[cfg(unix)]
fn sanitize_host_env(cmd: &mut Command) {
    // Host 7-Zip binaries crash if they inherit PyInstaller's _MEIPASS or
    // AppImage's $APPDIR/usr/lib via LD_LIBRARY_PATH.
    let appdir = std::env::var("APPDIR")
        .ok()
        .filter(|v| !v.trim().is_empty());
    let in_appimage = appdir.is_some()
        || std::env::var("APPIMAGE")
            .map(|v| !v.trim().is_empty())
            .unwrap_or(false);

    let filter_ld = |raw: &str| -> Option<String> {
        let kept: Vec<&str> = raw
            .split(':')
            .map(str::trim)
            .filter(|entry| {
                if entry.is_empty() || entry.starts_with("/tmp/.mount_") {
                    return false;
                }
                if let Some(ref dir) = appdir {
                    let p = dir.trim_end_matches('/');
                    let e = entry.trim_end_matches('/');
                    if e == p
                        || e.strip_prefix(p)
                            .map(|r| r.starts_with('/'))
                            .unwrap_or(false)
                    {
                        return false;
                    }
                }
                true
            })
            .collect();
        if kept.is_empty() {
            None
        } else {
            Some(kept.join(":"))
        }
    };

    if let Ok(orig) = std::env::var("LD_LIBRARY_PATH_ORIG") {
        cmd.env_remove("LD_LIBRARY_PATH_ORIG");
        match filter_ld(&orig) {
            Some(cleaned) => {
                cmd.env("LD_LIBRARY_PATH", cleaned);
            }
            None => {
                cmd.env_remove("LD_LIBRARY_PATH");
            }
        }
    } else if in_appimage {
        if let Ok(cur) = std::env::var("LD_LIBRARY_PATH") {
            match filter_ld(&cur) {
                Some(cleaned) => {
                    cmd.env("LD_LIBRARY_PATH", cleaned);
                }
                None => {
                    cmd.env_remove("LD_LIBRARY_PATH");
                }
            }
        }
    }
    if in_appimage {
        for var in ["LD_PRELOAD", "APPIMAGE", "APPDIR", "ARGV0", "OWD"] {
            cmd.env_remove(var);
        }
    }
}

pub struct Entry {
    pub path: String,
    pub directory: bool,
    pub size: u64,
    pub compressed_size: u64,
    pub encrypted: bool,
    pub is_link: bool,
    pub hard_link: Option<String>,
}

/// Start 7-Zip. Other programs can read a command line, so on Windows the
/// password goes through stdin instead. Older Linux builds ask the terminal and
/// ignore stdin, so elsewhere it stays an argument.
fn run(mut cmd: Command, password: Option<&str>) -> Result<std::process::Child, String> {
    let password = password.filter(|p| !p.is_empty());
    let through_stdin = cfg!(windows) && password.is_some();
    if through_stdin {
        cmd.stdin(Stdio::piped());
    }
    let mut child = cmd.spawn().map_err(|e| format!("could not run 7-Zip: {e}"))?;
    if let (true, Some(password), Some(mut stdin)) = (through_stdin, password, child.stdin.take()) {
        use std::io::Write;
        // 7-Zip closes the pipe without reading when no password is needed.
        if let Err(error) = writeln!(stdin, "{password}") {
            eprintln!("[SEVENZIP_PASSWORD_UNREAD] {error}");
        }
    }
    Ok(child)
}

/// `-p` alone means "no password", so 7-Zip fails instead of asking.
fn password_flag(password: Option<&str>) -> Option<String> {
    match password.filter(|p| !p.is_empty()) {
        Some(_) if cfg!(windows) => None,
        Some(pw) => Some(format!("-p{pw}")),
        None => Some("-p".to_string()),
    }
}

fn redact_secret(text: &str, password: Option<&str>) -> String {
    match password.filter(|p| !p.is_empty()) {
        Some(pw) => text.replace(pw, "[REDACTED]"),
        None => text.to_string(),
    }
}

fn classify_error(stderr: &str, password: Option<&str>, context: &str) -> String {
    let cleaned = redact_secret(stderr.trim(), password);
    let lower = cleaned.to_ascii_lowercase();
    let is_password_error = lower.contains("wrong password")
        || lower.contains("encrypted archive")
        || lower.contains("encrypted file")
        || lower.contains("can not open encrypted");
    if is_password_error {
        if password.is_some_and(|p| !p.is_empty()) {
            return format!("{WRONG_PASSWORD} ({context})");
        }
        return format!("{PASSWORD_REQUIRED} ({context})");
    }
    format!("{context}: {cleaned}")
}

/// `7z l -slt` technical listing, parsed into entries.
pub fn list(archive: &Path, password: Option<&str>) -> Result<Vec<Entry>, String> {
    let tool = seven_zip().ok_or(MISSING)?;
    let pw_arg = password_flag(password);
    let mut cmd = command(&tool);
    cmd.args(["l", "-slt", "-ba", "-sccUTF-8"]).args(&pw_arg).arg("--").arg(archive);
    let output = run(cmd, password)?
        .wait_with_output()
        .map_err(|e| format!("could not run 7-Zip: {e}"))?;
    if !output.status.success() {
        let detail = String::from_utf8_lossy(&output.stderr);
        return Err(classify_error(
            &detail,
            password,
            "7-Zip could not read the archive",
        ));
    }
    Ok(parse_listing(&String::from_utf8_lossy(&output.stdout)))
}

pub fn parse_listing(text: &str) -> Vec<Entry> {
    let mut entries = Vec::new();
    for block in text.replace("\r\n", "\n").split("\n\n") {
        let field = |name: &str| {
            block.lines().find_map(|line| {
                line.strip_prefix(name)
                    .and_then(|rest| rest.strip_prefix(" = "))
                    .map(str::to_string)
            })
        };
        let Some(path) = field("Path") else { continue };
        let attrs = field("Attributes").unwrap_or_default();
        let mode = field("Mode").unwrap_or_default();
        let is_link = field("Symbolic Link").is_some_and(|v| !v.is_empty())
            || mode.starts_with('l')
            || attrs.contains('L');
        entries.push(Entry {
            path: path.replace('\\', "/"),
            directory: field("Folder").as_deref() == Some("+") || attrs.starts_with('D'),
            size: field("Size").and_then(|s| s.parse().ok()).unwrap_or(0),
            compressed_size: field("Packed Size")
                .and_then(|s| s.parse().ok())
                .unwrap_or(0),
            encrypted: field("Encrypted").as_deref() == Some("+"),
            is_link,
            hard_link: field("Hard Link").filter(|v| !v.is_empty()).map(|v| v.replace('\\', "/")),
        });
    }
    entries
}

/// Extract everything into `staging` (which must exist and be empty).
pub fn extract(
    archive: &Path,
    staging: &Path,
    password: Option<&str>,
    cancel: &Arc<AtomicBool>,
) -> Result<(), String> {
    let tool = seven_zip().ok_or(MISSING)?;
    let pw_arg = password_flag(password);
    let mut cmd = command(&tool);
    // -bso0 -bsp0: nobody reads stdout here, and a full pipe would stop 7-Zip.
    cmd.args(["x", "-y", "-aoa", "-sccUTF-8", "-bso0", "-bsp0"])
        .args(&pw_arg)
        .arg(format!("-o{}", staging.display()))
        .arg("--")
        .arg(archive);
    let mut child = run(cmd, password)?;
    loop {
        if cancel.load(Ordering::SeqCst) {
            let _ = child.kill();
            let _ = child.wait();
            return Err("cancelled".into());
        }
        match child.try_wait().map_err(|e| e.to_string())? {
            Some(status) if status.success() => return Ok(()),
            Some(status) => {
                let mut detail = String::new();
                if let Some(mut stderr) = child.stderr.take() {
                    use std::io::Read;
                    let _ = stderr.read_to_string(&mut detail);
                }
                eprintln!("[SEVENZIP_FAILED] {status}: {}", redact_secret(detail.trim(), password));
                return Err(classify_error(
                    &detail,
                    password,
                    &format!("7-Zip failed ({status})"),
                ));
            }
            None => std::thread::sleep(Duration::from_millis(100)),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_a_technical_listing() {
        let listing = "Path = Game/part.bin\r\nFolder = -\r\nSize = 1048576\r\nPacked Size = 524288\r\nEncrypted = -\r\n\r\nPath = Game\r\nFolder = +\r\nSize = 0\r\n\r\nPath = secret.txt\r\nSize = 10\r\nEncrypted = +\r\n";
        let entries = parse_listing(listing);
        assert_eq!(entries.len(), 3);
        assert_eq!(entries[0].path, "Game/part.bin");
        assert_eq!(
            (entries[0].size, entries[0].compressed_size),
            (1_048_576, 524_288)
        );
        assert!(entries[1].directory);
        assert!(entries[2].encrypted);
        assert!(!entries[0].is_link);
    }

    #[test]
    fn classifies_and_redacts_password_errors() {
        let req = classify_error(
            "ERROR: Can not open encrypted archive. Wrong password?",
            None,
            "7-Zip failed",
        );
        assert!(req.starts_with(PASSWORD_REQUIRED), "{req}");

        let wrong = classify_error(
            "ERROR: Data Error in encrypted file. Wrong password? secret123",
            Some("secret123"),
            "7-Zip failed",
        );
        assert!(wrong.starts_with(WRONG_PASSWORD), "{wrong}");
        assert!(!wrong.contains("secret123"), "{wrong}");
    }
}

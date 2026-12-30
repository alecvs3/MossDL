//! Native Clearcote discovery, `.mossdl-clearcote.json` status manifest,
//! and SHA-256 verification helper (matching `engine/clearcote_manager.py`).

use std::fs::File;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

pub const MANIFEST_NAME: &str = ".mossdl-clearcote.json";

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ClearcoteStatusManifest {
    pub exe_path: String,
    pub exe_size: u64,
    pub exe_mtime_ns: u128,
    pub version: Option<String>,
    pub size_mb: f64,
    pub can_run: bool,
    pub verification: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub verified_at: Option<f64>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ClearcoteStatus {
    pub installed: bool,
    pub verification: Option<String>,
    pub executable: Option<String>,
    pub version: Option<String>,
    pub size_mb: f64,
    pub can_run: bool,
    pub supported: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub unsupported_reason: Option<String>,
}

/// Return `(supported, reason)` matching `is_clearcote_platform_supported` in Python.
pub fn is_clearcote_platform_supported(os: &str, arch: &str) -> (bool, Option<String>) {
    let o = os.to_ascii_lowercase();
    let a = arch.to_ascii_lowercase();
    if (o == "macos" || o == "darwin") && !matches!(a.as_str(), "aarch64" | "arm64") {
        return (
            false,
            Some("Clearcote does not publish macOS Intel (x64) builds; use Camoufox instead.".to_owned()),
        );
    }
    (true, None)
}

/// Return `true` if an archive member should be omitted during extraction.
pub fn is_clearcote_stripped_member(member_path: &str) -> bool {
    let fn_norm = member_path.replace('\\', "/");
    let base = fn_norm.rsplit('/').next().unwrap_or("").to_ascii_lowercase();
    if fn_norm.contains("locales/") && !base.is_empty() && base != "en-us.pak" {
        return true;
    }
    let lower = fn_norm.to_ascii_lowercase();
    if lower.contains("vklayer_khronos_validation") || lower.contains("vkicd_mock_icd") {
        return true;
    }
    matches!(base.as_str(), "clearcote_lab.exe" | "clearcote_lab")
}

/// Compute `(canonical_path_string, size_bytes, mtime_nanos)` fingerprint for an executable.
pub fn exe_fingerprint(exe: &Path) -> Result<(String, u64, u128), String> {
    let meta = std::fs::metadata(exe)
        .map_err(|e| format!("Failed to stat Clearcote executable {}: {e}", exe.display()))?;
    let mtime_ns = meta
        .modified()
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    Ok((exe.to_string_lossy().into_owned(), meta.len(), mtime_ns))
}

/// Read and fingerprint-validate `.mossdl-clearcote.json` next to `exe`.
pub fn read_status_manifest(exe: &Path) -> Option<ClearcoteStatusManifest> {
    let (exe_path, exe_size, exe_mtime_ns) = exe_fingerprint(exe).ok()?;
    let manifest_path = exe.parent()?.join(MANIFEST_NAME);
    let raw = std::fs::read_to_string(manifest_path).ok()?;
    let data: ClearcoteStatusManifest = serde_json::from_str(&raw).ok()?;
    if data.exe_path != exe_path || data.exe_size != exe_size || data.exe_mtime_ns != exe_mtime_ns {
        return None;
    }
    if !matches!(data.verification.as_str(), "discovered" | "verified" | "failed") {
        return None;
    }
    Some(data)
}

/// Write `.mossdl-clearcote.json` next to `exe`.
pub fn write_status_manifest(
    exe: &Path,
    manifest: &ClearcoteStatusManifest,
) -> Result<PathBuf, String> {
    let parent = exe
        .parent()
        .ok_or_else(|| format!("Executable has no parent directory: {}", exe.display()))?;
    let manifest_path = parent.join(MANIFEST_NAME);
    let serialized = serde_json::to_string_pretty(manifest)
        .map_err(|e| format!("Failed to serialize Clearcote manifest: {e}"))?;
    std::fs::write(&manifest_path, serialized)
        .map_err(|e| format!("Failed to write {}: {e}", manifest_path.display()))?;
    Ok(manifest_path)
}

/// Detect Chromium side-by-side `<major.minor.build.patch>.manifest` version without spawning.
pub fn detect_chromium_version_fast(exe: &Path) -> Option<String> {
    let parent = exe.parent()?;
    let entries = std::fs::read_dir(parent).ok()?;
    for entry in entries.flatten() {
        let path = entry.path();
        if path.extension().and_then(|e| e.to_str()) == Some("manifest") {
            if let Some(stem) = path.file_stem().and_then(|s| s.to_str()) {
                let parts: Vec<&str> = stem.split('.').collect();
                if parts.len() == 4 && parts.iter().all(|p| !p.is_empty() && p.chars().all(|c| c.is_ascii_digit())) {
                    return Some(stem.to_owned());
                }
            }
        }
    }
    None
}

/// Search a specific Clearcote install directory for the platform executable.
pub fn find_clearcote_executable_in(base_dir: &Path) -> Option<PathBuf> {
    if !base_dir.is_dir() {
        return None;
    }
    let names: &[&str] = if cfg!(windows) {
        &["chrome.exe", "clearcote.exe"]
    } else if cfg!(target_os = "macos") {
        &["clearcote", "chrome"]
    } else {
        &["chrome", "clearcote", "chrome-wrapper"]
    };

    for name in names {
        let direct = base_dir.join(name);
        if direct.is_file() {
            return Some(direct);
        }
    }

    // One-level nested directory (e.g. `clearcote/chrome-win64/chrome.exe`)
    if let Ok(entries) = std::fs::read_dir(base_dir) {
        let mut subdirs: Vec<PathBuf> = entries
            .flatten()
            .map(|e| e.path())
            .filter(|p| p.is_dir())
            .collect();
        subdirs.sort();
        for sub in subdirs {
            for name in names {
                let candidate = sub.join(name);
                if candidate.is_file() {
                    return Some(candidate);
                }
            }
            // macOS `.app/Contents/MacOS/*` bundle
            if cfg!(target_os = "macos") {
                let macos_dir = sub.join("Contents").join("MacOS");
                if let Ok(bins) = std::fs::read_dir(macos_dir) {
                    for b in bins.flatten() {
                        if b.path().is_file() {
                            return Some(b.path());
                        }
                    }
                }
            }
        }
    }
    None
}

/// Cross-platform Clearcote binary discovery (env `CLEARCOTE_DIR`, default MossDL solver
/// directory, and standard OS locations).
pub fn find_clearcote_executable() -> Option<PathBuf> {
    if let Ok(env_dir) = std::env::var("CLEARCOTE_DIR") {
        let p = PathBuf::from(env_dir);
        if p.is_file() {
            return Some(p);
        }
        if let Some(found) = find_clearcote_executable_in(&p) {
            return Some(found);
        }
    }

    for candidate_dir in default_clearcote_dirs() {
        if let Some(found) = find_clearcote_executable_in(&candidate_dir) {
            return Some(found);
        }
    }

    for direct in standard_os_candidates() {
        if direct.is_file() {
            return Some(direct);
        }
    }
    None
}

/// Installed Chrome or Chromium, for when Clearcote is missing or does not start.
pub fn system_chrome_candidates() -> Vec<PathBuf> {
    let mut out: Vec<PathBuf> = Vec::new();
    #[cfg(windows)]
    for key in ["PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"] {
        if let Ok(base) = std::env::var(key) {
            out.push(Path::new(&base).join("Google").join("Chrome").join("Application").join("chrome.exe"));
        }
    }
    #[cfg(target_os = "macos")]
    out.extend(["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome", "/Applications/Chromium.app/Contents/MacOS/Chromium"].map(PathBuf::from));
    #[cfg(all(unix, not(target_os = "macos")))]
    out.extend(["/usr/bin/google-chrome", "/usr/bin/google-chrome-stable", "/usr/bin/chromium", "/usr/bin/chromium-browser"].map(PathBuf::from));
    out.retain(|p| p.is_file());
    out
}

fn default_clearcote_dirs() -> Vec<PathBuf> {
    let mut dirs = Vec::new();
    #[cfg(windows)]
    if let Ok(local) = std::env::var("LOCALAPPDATA") {
        dirs.push(Path::new(&local).join("TransferManager").join("solvers").join("clearcote"));
        dirs.push(Path::new(&local).join("MossDL").join("solvers").join("clearcote"));
    }
    #[cfg(target_os = "macos")]
    if let Ok(home) = std::env::var("HOME") {
        dirs.push(
            Path::new(&home)
                .join("Library")
                .join("Application Support")
                .join("TransferManager")
                .join("solvers")
                .join("clearcote"),
        );
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    if let Ok(home) = std::env::var("HOME") {
        dirs.push(
            Path::new(&home)
                .join(".local")
                .join("share")
                .join("TransferManager")
                .join("solvers")
                .join("clearcote"),
        );
    }
    dirs
}

fn standard_os_candidates() -> Vec<PathBuf> {
    #[cfg(windows)]
    {
        let mut out = Vec::new();
        for env_key in ["LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"] {
            if let Ok(base) = std::env::var(env_key) {
                out.push(Path::new(&base).join("Clearcote").join("chrome.exe"));
                if env_key == "LOCALAPPDATA" {
                    out.push(Path::new(&base).join("Programs").join("Clearcote").join("chrome.exe"));
                }
            }
        }
        if let Ok(profile) = std::env::var("USERPROFILE") {
            out.push(Path::new(&profile).join(".clearcote").join("chrome.exe"));
        }
        out
    }
    #[cfg(target_os = "macos")]
    {
        let mut out = vec![
            PathBuf::from("/Applications/Clearcote.app/Contents/MacOS/Clearcote"),
            PathBuf::from("/Applications/Clearcote.app/Contents/MacOS/Chromium"),
        ];
        if let Ok(home) = std::env::var("HOME") {
            out.push(Path::new(&home).join("Applications/Clearcote.app/Contents/MacOS/Clearcote"));
            out.push(Path::new(&home).join(".clearcote/chrome"));
        }
        out
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        let mut out = vec![PathBuf::from("/opt/clearcote/chrome")];
        if let Ok(home) = std::env::var("HOME") {
            out.push(Path::new(&home).join(".clearcote/chrome"));
            out.push(Path::new(&home).join(".local/share/clearcote/chrome"));
        }
        out
    }
}

/// Compute lowercase hex SHA-256 digest of a file on disk.
pub fn sha256_file(path: &Path) -> Result<String, String> {
    let mut file = File::open(path)
        .map_err(|e| format!("Failed to open {} for SHA-256: {e}", path.display()))?;
    let mut hasher = Sha256::new();
    let mut buf = [0u8; 64 * 1024];
    loop {
        let n = file
            .read(&mut buf)
            .map_err(|e| format!("Failed to read {} for SHA-256: {e}", path.display()))?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Ok(hex::encode(hasher.finalize()))
}

/// Verify a file against an expected hex SHA-256 digest (case-insensitive).
pub fn verify_sha256(path: &Path, expected_hex: &str) -> Result<bool, String> {
    let actual = sha256_file(path)?;
    Ok(actual.eq_ignore_ascii_case(expected_hex.trim()))
}

pub fn now_unix_secs() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}

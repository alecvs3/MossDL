//! Native filesystem probes for adblock filter lists and stealth browser installations
//! (Clearcote and Camoufox), extracted from router.rs.

use serde_json::{json, Value};
use std::path::{Path, PathBuf};

const ADBLOCK_FULL_LISTS: &[&str] = &[
    "easylist",
    "easyprivacy",
    "ublock-filters",
    "ublock-badware",
    "peter-lowe",
];

pub(crate) fn adblock_status_from_dir(data_dir: &Path) -> Value {
    let dir = data_dir.join("adblock");
    let mut lists = Vec::with_capacity(ADBLOCK_FULL_LISTS.len());
    let mut any_nonempty = false;
    for name in ADBLOCK_FULL_LISTS {
        let path = dir.join(format!("{name}.txt"));
        let (bytes, updated_at) = match std::fs::metadata(&path) {
            Ok(meta) if meta.is_file() => {
                let len = meta.len();
                if len > 0 {
                    any_nonempty = true;
                }
                let mtime = meta
                    .modified()
                    .ok()
                    .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
                    .map(|d| d.as_secs_f64());
                (Some(len), mtime)
            }
            _ => (None, None),
        };
        lists.push(json!({
            "name": name,
            "bytes": bytes,
            "updated_at": updated_at,
        }));
    }
    let cache_bytes = std::fs::metadata(dir.join("engine.dat"))
        .ok()
        .filter(|m| m.is_file())
        .map(|m| m.len());
    json!({
        "lists": lists,
        "builtin_only": !any_nonempty,
        "cache_bytes": cache_bytes,
    })
}

fn user_home_dir() -> Option<PathBuf> {
    #[cfg(windows)]
    {
        std::env::var_os("USERPROFILE")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
            .or_else(|| {
                let drive = std::env::var_os("HOMEDRIVE")?;
                let path = std::env::var_os("HOMEPATH")?;
                let mut joined = PathBuf::from(drive);
                joined.push(path);
                Some(joined)
            })
    }
    #[cfg(not(windows))]
    {
        std::env::var_os("HOME").filter(|v| !v.is_empty()).map(PathBuf::from)
    }
}

fn fresh_sandbox_root() -> Option<PathBuf> {
    std::env::var("MOSSDL_FRESH_SANDBOX_DIR")
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .map(PathBuf::from)
}

fn default_solver_root() -> Option<PathBuf> {
    #[cfg(windows)]
    {
        let base = std::env::var_os("LOCALAPPDATA")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
            .or_else(|| user_home_dir().map(|h| h.join("AppData").join("Local")))?;
        Some(base.join("TransferManager").join("solvers"))
    }
    #[cfg(target_os = "macos")]
    {
        Some(
            user_home_dir()?
                .join("Library")
                .join("Application Support")
                .join("ai.transfer.manager")
                .join("solvers"),
        )
    }
    #[cfg(all(not(windows), not(target_os = "macos")))]
    {
        let base = std::env::var_os("XDG_DATA_HOME")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
            .or_else(|| user_home_dir().map(|h| h.join(".local").join("share")))?;
        Some(base.join("ai.transfer.manager").join("solvers"))
    }
}

pub(crate) fn file_fingerprint(path: &Path) -> Option<(String, u64, u128)> {
    let meta = std::fs::metadata(path).ok()?;
    if !meta.is_file() {
        return None;
    }
    let mtime_ns = meta
        .modified()
        .ok()?
        .duration_since(std::time::UNIX_EPOCH)
        .ok()?
        .as_nanos();
    Some((path.to_string_lossy().into_owned(), meta.len(), mtime_ns))
}

fn dir_size_mb(dir: &Path) -> Option<f64> {
    let mut total: u64 = 0;
    let mut stack = vec![dir.to_path_buf()];
    while let Some(cur) = stack.pop() {
        let entries = std::fs::read_dir(&cur).ok()?;
        for entry in entries.flatten() {
            let Ok(meta) = entry.metadata() else { continue };
            if meta.is_file() {
                total = total.saturating_add(meta.len());
            } else if meta.is_dir() {
                stack.push(entry.path());
            }
        }
    }
    Some(total as f64 / (1024.0 * 1024.0))
}

fn round1(v: f64) -> f64 {
    (v * 10.0).round() / 10.0
}

fn find_in_path(bin_name: &str) -> Option<PathBuf> {
    let path_var = std::env::var_os("PATH")?;
    for dir in std::env::split_paths(&path_var) {
        let candidate = dir.join(bin_name);
        if candidate.is_file() {
            return Some(candidate);
        }
        #[cfg(windows)]
        if !bin_name.to_ascii_lowercase().ends_with(".exe") {
            let exe = dir.join(format!("{bin_name}.exe"));
            if exe.is_file() {
                return Some(exe);
            }
        }
    }
    None
}

fn is_executable_file(path: &Path) -> bool {
    if !path.is_file() {
        return false;
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        std::fs::metadata(path)
            .map(|m| (m.permissions().mode() & 0o111) != 0)
            .unwrap_or(false)
    }
    #[cfg(not(unix))]
    {
        true
    }
}

fn is_dotted_quad_version(s: &str) -> bool {
    let mut count = 0;
    for part in s.split('.') {
        if part.is_empty() || !part.bytes().all(|b| b.is_ascii_digit()) {
            return false;
        }
        count += 1;
    }
    count == 4
}

fn detect_chromium_version_fast(exe: &Path) -> Option<String> {
    let parent = exe.parent()?;
    for entry in std::fs::read_dir(parent).ok()?.flatten() {
        let path = entry.path();
        if path.extension().and_then(|e| e.to_str()) == Some("manifest") {
            if let Some(stem) = path.file_stem().and_then(|s| s.to_str()) {
                if is_dotted_quad_version(stem) {
                    return Some(stem.to_string());
                }
            }
        }
    }
    None
}

fn detect_camoufox_version_fast(exe: &Path) -> Option<String> {
    let version_file = exe.parent()?.join("version.json");
    let raw = std::fs::read_to_string(version_file).ok()?;
    let data: Value = serde_json::from_str(&raw).ok()?;
    let ver = data.get("version").and_then(Value::as_str).map(str::trim).unwrap_or("");
    let rel = data.get("release").and_then(Value::as_str).map(str::trim).unwrap_or("");
    if !ver.is_empty() && !rel.is_empty() {
        Some(format!("{ver}-{rel}"))
    } else if !ver.is_empty() {
        Some(ver.to_string())
    } else {
        None
    }
}

fn sorted_child_dirs(dir: &Path, reverse: bool) -> Vec<PathBuf> {
    let Ok(entries) = std::fs::read_dir(dir) else {
        return Vec::new();
    };
    let mut dirs: Vec<PathBuf> = entries
        .flatten()
        .map(|e| e.path())
        .filter(|p| p.is_dir())
        .collect();
    dirs.sort();
    if reverse {
        dirs.reverse();
    }
    dirs
}

fn find_clearcote_executable(cdir: Option<&Path>, allow_system_fallback: bool) -> Option<PathBuf> {
    if let Some(dir) = cdir {
        #[cfg(windows)]
        let names: &[&str] = &["chrome.exe", "clearcote.exe"];
        #[cfg(target_os = "macos")]
        let names: &[&str] = &["clearcote", "chrome"];
        #[cfg(all(not(windows), not(target_os = "macos")))]
        let names: &[&str] = &["chrome", "clearcote", "chrome-wrapper"];

        for name in names {
            let exe = dir.join(name);
            if exe.is_file() {
                return Some(exe);
            }
        }
        #[cfg(target_os = "macos")]
        {
            for root in std::iter::once(dir.to_path_buf()).chain(sorted_child_dirs(dir, false)) {
                for app in sorted_child_dirs(&root, false) {
                    if app.extension().and_then(|e| e.to_str()) == Some("app") {
                        let macos_dir = app.join("Contents").join("MacOS");
                        if let Ok(entries) = std::fs::read_dir(macos_dir) {
                            let mut bins: Vec<PathBuf> = entries.flatten().map(|e| e.path()).collect();
                            bins.sort();
                            for bin in bins {
                                if is_executable_file(&bin) {
                                    return Some(bin);
                                }
                            }
                        }
                    }
                }
            }
        }
        let sub_names: &[&str] = if cfg!(windows) {
            &["chrome.exe", "clearcote.exe"]
        } else {
            &["chrome", "clearcote"]
        };
        for child in sorted_child_dirs(dir, false) {
            for name in sub_names {
                let p = child.join(name);
                if is_executable_file(&p) {
                    return Some(p);
                }
            }
        }
    }

    if !allow_system_fallback {
        return None;
    }

    let path_bins: &[&str] = if cfg!(windows) {
        &["clearcote", "clearcote.exe", "chrome.exe"]
    } else {
        &["clearcote"]
    };
    for bin_name in path_bins {
        if let Some(found) = find_in_path(bin_name) {
            if bin_name.starts_with("clearcote")
                || found.to_string_lossy().to_ascii_lowercase().contains("clearcote")
            {
                return Some(found);
            }
        }
    }

    #[cfg(windows)]
    let candidates: Vec<PathBuf> = {
        let mut c = Vec::new();
        if let Some(la) = std::env::var_os("LOCALAPPDATA").filter(|v| !v.is_empty()).map(PathBuf::from) {
            c.push(la.join("Clearcote").join("chrome.exe"));
            c.push(la.join("Programs").join("Clearcote").join("chrome.exe"));
        }
        if let Some(pf) = std::env::var_os("PROGRAMFILES").filter(|v| !v.is_empty()).map(PathBuf::from) {
            c.push(pf.join("Clearcote").join("chrome.exe"));
        }
        if let Some(pf86) = std::env::var_os("PROGRAMFILES(X86)").filter(|v| !v.is_empty()).map(PathBuf::from) {
            c.push(pf86.join("Clearcote").join("chrome.exe"));
        }
        if let Some(home) = user_home_dir() {
            c.push(home.join(".clearcote").join("chrome.exe"));
        }
        c
    };
    #[cfg(target_os = "macos")]
    let candidates: Vec<PathBuf> = {
        let mut c = vec![
            PathBuf::from("/Applications/Clearcote.app/Contents/MacOS/Clearcote"),
            PathBuf::from("/Applications/Clearcote.app/Contents/MacOS/Chromium"),
        ];
        if let Some(home) = user_home_dir() {
            c.push(home.join("Applications/Clearcote.app/Contents/MacOS/Clearcote"));
            c.push(home.join(".clearcote/chrome"));
        }
        c
    };
    #[cfg(all(not(windows), not(target_os = "macos")))]
    let candidates: Vec<PathBuf> = {
        let mut c = Vec::new();
        if let Some(home) = user_home_dir() {
            c.push(home.join(".clearcote/chrome"));
            c.push(home.join(".local/share/clearcote/chrome"));
        }
        c.push(PathBuf::from("/opt/clearcote/chrome"));
        c
    };
    candidates.into_iter().find(|p| p.is_file())
}

pub(crate) fn clearcote_status_from_dir(cdir: Option<&Path>, allow_system_fallback: bool) -> Value {
    let not_installed = || {
        json!({
            "installed": false,
            "executable": Value::Null,
            "version": Value::Null,
            "size_mb": 0.0,
            "can_run": false,
        })
    };
    let Some(exe) = find_clearcote_executable(cdir, allow_system_fallback) else {
        return not_installed();
    };
    let Some(fp) = file_fingerprint(&exe) else {
        return not_installed();
    };
    if let Some(parent) = exe.parent() {
        let manifest_path = parent.join(".mossdl-clearcote.json");
        if let Ok(raw) = std::fs::read_to_string(&manifest_path) {
            if let Ok(Value::Object(data)) = serde_json::from_str::<Value>(&raw) {
                let path_ok = data.get("exe_path").and_then(Value::as_str) == Some(fp.0.as_str());
                let size_ok = data.get("exe_size").and_then(Value::as_u64) == Some(fp.1);
                let mtime_ok = data.get("exe_mtime_ns").and_then(Value::as_u64) == Some(fp.2 as u64);
                let size_mb = data.get("size_mb").and_then(Value::as_f64);
                let verification = data
                    .get("verification")
                    .and_then(Value::as_str)
                    .unwrap_or("discovered");
                if path_ok
                    && size_ok
                    && mtime_ok
                    && size_mb.is_some()
                    && matches!(verification, "discovered" | "verified" | "failed")
                {
                    return json!({
                        "installed": verification != "failed",
                        "verification": verification,
                        "executable": fp.0,
                        "version": data.get("version").cloned().unwrap_or(Value::Null),
                        "size_mb": round1(size_mb.unwrap()),
                        "can_run": verification != "failed",
                    });
                }
            }
        }
    }
    let total_size = exe.parent().and_then(dir_size_mb).unwrap_or(446.5);
    let version = detect_chromium_version_fast(&exe).unwrap_or_else(|| "149.0.7827.114".to_string());
    json!({
        "installed": true,
        "verification": "discovered",
        "executable": fp.0,
        "version": version,
        "size_mb": round1(total_size),
        "can_run": true,
    })
}

pub(crate) fn clearcote_status_native() -> Value {
    let sandbox = fresh_sandbox_root();
    let allow_system = sandbox.is_none();
    let cdir = if let Some(sb) = sandbox {
        Some(sb.join("clearcote"))
    } else if let Some(env_dir) = std::env::var_os("CLEARCOTE_DIR")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .filter(|p| p.exists())
    {
        Some(env_dir)
    } else {
        default_solver_root().map(|r| r.join("clearcote"))
    };
    clearcote_status_from_dir(cdir.as_deref(), allow_system)
}

fn find_camoufox_in_dir(dir: &Path) -> Option<PathBuf> {
    #[cfg(target_os = "macos")]
    {
        let app_direct = dir.join("Camoufox.app/Contents/MacOS/camoufox");
        if app_direct.is_file() {
            return Some(app_direct);
        }
        for child in sorted_child_dirs(dir, true) {
            let app_nested = child.join("Camoufox.app/Contents/MacOS/camoufox");
            if app_nested.is_file() {
                return Some(app_nested);
            }
        }
    }

    #[cfg(windows)]
    let exe_names: &[&str] = &["camoufox.exe", "camoucat.exe"];
    #[cfg(target_os = "macos")]
    let exe_names: &[&str] = &["camoufox"];
    #[cfg(all(not(windows), not(target_os = "macos")))]
    let exe_names: &[&str] = &["camoufox-bin"];

    for candidate_name in exe_names {
        let direct = dir.join(candidate_name);
        if direct.is_file() {
            return Some(direct);
        }
        for child in sorted_child_dirs(dir, true) {
            let nested = child.join(candidate_name);
            if nested.is_file() {
                return Some(nested);
            }
        }
    }
    None
}

fn find_camoufox_executable(cdir: Option<&Path>, allow_system_fallback: bool) -> Option<PathBuf> {
    if let Some(dir) = cdir {
        if let Some(found) = find_camoufox_in_dir(dir) {
            return Some(found);
        }
    }
    if !allow_system_fallback {
        return None;
    }

    #[cfg(windows)]
    let exe_names: &[&str] = &["camoufox.exe", "camoucat.exe"];
    #[cfg(target_os = "macos")]
    let exe_names: &[&str] = &["camoufox"];
    #[cfg(all(not(windows), not(target_os = "macos")))]
    let exe_names: &[&str] = &["camoufox-bin"];

    let mut cache_roots: Vec<PathBuf> = Vec::new();
    #[cfg(windows)]
    if let Some(la) = std::env::var_os("LOCALAPPDATA").filter(|v| !v.is_empty()).map(PathBuf::from) {
        cache_roots.push(la.join("camoufox").join("camoufox").join("Cache"));
    }
    #[cfg(target_os = "macos")]
    if let Some(home) = user_home_dir() {
        cache_roots.push(home.join("Library").join("Caches").join("camoufox"));
    }
    #[cfg(all(not(windows), not(target_os = "macos")))]
    if let Some(cache) = std::env::var_os("XDG_CACHE_HOME")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .or_else(|| user_home_dir().map(|h| h.join(".cache")))
    {
        cache_roots.push(cache.join("camoufox"));
    }

    for root in cache_roots {
        if !root.exists() {
            continue;
        }
        if let Some(found) = find_camoufox_in_dir(&root) {
            return Some(found);
        }
        // Also check browsers/*/*/<exe_name> (newest mtime first).
        let browsers_dir = root.join("browsers");
        if browsers_dir.is_dir() {
            let mut matches: Vec<(u128, PathBuf)> = Vec::new();
            for d1 in sorted_child_dirs(&browsers_dir, true) {
                for d2 in sorted_child_dirs(&d1, true) {
                    for candidate_name in exe_names {
                        let candidate = d2.join(candidate_name);
                        if let Some((_, _, mtime)) = file_fingerprint(&candidate) {
                            matches.push((mtime, candidate));
                        }
                    }
                }
            }
            matches.sort_by(|a, b| b.0.cmp(&a.0));
            if let Some((_, best)) = matches.into_iter().next() {
                return Some(best);
            }
        }
    }

    for bin_name in exe_names.iter().copied().chain(["camoufox"]) {
        if let Some(found) = find_in_path(bin_name) {
            return Some(found);
        }
    }
    None
}

pub(crate) fn camoufox_status_from_dir(cdir: Option<&Path>, allow_system_fallback: bool) -> Value {
    let not_installed = || {
        json!({
            "installed": false,
            "executable": Value::Null,
            "version": Value::Null,
            "size_mb": 0.0,
            "can_run": false,
        })
    };
    let Some(exe) = find_camoufox_executable(cdir, allow_system_fallback) else {
        return not_installed();
    };
    let Some(fp) = file_fingerprint(&exe) else {
        return not_installed();
    };
    if let Some(parent) = exe.parent() {
        let manifest_path = parent.join(".mossdl-camoufox.json");
        if let Ok(raw) = std::fs::read_to_string(&manifest_path) {
            if let Ok(Value::Object(data)) = serde_json::from_str::<Value>(&raw) {
                let path_ok = data.get("exe_path").and_then(Value::as_str) == Some(fp.0.as_str());
                let size_ok = data.get("exe_size").and_then(Value::as_u64) == Some(fp.1);
                let mtime_ok = data.get("exe_mtime_ns").and_then(Value::as_u64) == Some(fp.2 as u64);
                let size_mb = data.get("size_mb").and_then(Value::as_f64);
                if path_ok && size_ok && mtime_ok && size_mb.is_some() {
                    return json!({
                        "installed": true,
                        "executable": fp.0,
                        "version": data.get("version").cloned().unwrap_or(Value::Null),
                        "size_mb": round1(size_mb.unwrap()),
                        "can_run": data.get("can_run").and_then(Value::as_bool).unwrap_or(true),
                    });
                }
            }
        }
    }
    let total_size = exe.parent().and_then(dir_size_mb).unwrap_or(380.0);
    let version = detect_camoufox_version_fast(&exe).unwrap_or_else(|| "unknown".to_string());
    json!({
        "installed": true,
        "executable": fp.0,
        "version": version,
        "size_mb": round1(total_size),
        "can_run": true,
    })
}

pub(crate) fn camoufox_status_native() -> Value {
    let sandbox = fresh_sandbox_root();
    let allow_system = sandbox.is_none();
    let cdir = if let Some(sb) = sandbox {
        Some(sb.join("camoufox"))
    } else if let Some(env_dir) = std::env::var_os("CAMOUFOX_DIR")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .filter(|p| p.exists())
    {
        Some(env_dir)
    } else {
        default_solver_root().map(|r| r.join("camoufox"))
    };
    camoufox_status_from_dir(cdir.as_deref(), allow_system)
}


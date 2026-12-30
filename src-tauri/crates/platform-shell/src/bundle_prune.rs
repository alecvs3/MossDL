//! Modular, manifest-driven upgrade straggler pruner for packaged resource directories.
//!
//! Each bundled component (e.g. `transfer-engine`, `transfer-core`, `archive-worker`,
//! `native-host`, or any future component) ships a `bundle-manifest.json` written by
//! `scripts/build_engine.py`. On startup — before any sidecar or Python engine spawns —
//! `prune_managed_bundles()` discovers every directory under `resource_dir` that carries
//! a manifest matching the running app version and removes leftover files and empty
//! directories from previous versions.
//!
//! Keeping this logic inside the Rust shell avoids custom NSIS `installerHooks`
//! (`RMDir /r` + `Sleep` loops) that trigger Microsoft Defender `Wacatac.!ml` false
//! positives on unsigned Windows installers, while working uniformly across NSIS, MSI,
//! and portable installs.

use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, HashSet};
use std::fs;
use std::io::ErrorKind;
use std::path::{Component, Path, PathBuf};
use std::time::UNIX_EPOCH;

pub const MANIFEST_FILENAME: &str = "bundle-manifest.json";
const STAMP_FILENAME: &str = ".bundle-prune-stamp.json";
const SUPPORTED_SCHEMA: u32 = 1;

#[derive(Debug, Deserialize)]
pub struct BundleManifest {
    pub schema: u32,
    pub component: String,
    pub app_version: String,
    pub files: Vec<String>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
struct StampEntry {
    app_version: String,
    manifest_len: u64,
    manifest_mtime_secs: u64,
    manifest_mtime_nanos: u32,
}

#[derive(Debug, Default, Serialize)]
pub struct PruneReport {
    pub components_checked: usize,
    pub components_pruned: usize,
    pub files_removed: usize,
    pub dirs_removed: usize,
    pub skipped: Vec<String>,
    pub errors: Vec<String>,
}

fn normalize_key(rel: &str) -> Option<String> {
    if rel.is_empty() || rel.contains('\0') {
        return None;
    }
    let unified = rel.replace('\\', "/");
    let path = Path::new(&unified);
    let mut parts: Vec<String> = Vec::new();
    for comp in path.components() {
        match comp {
            Component::Normal(seg) => {
                let s = seg.to_str()?;
                if s.is_empty() || s.contains(':') {
                    return None;
                }
                #[cfg(windows)]
                parts.push(s.to_ascii_lowercase());
                #[cfg(not(windows))]
                parts.push(s.to_string());
            }
            Component::CurDir => {}
            Component::ParentDir | Component::RootDir | Component::Prefix(_) => return None,
        }
    }
    if parts.is_empty() {
        return None;
    }
    Some(parts.join("/"))
}

fn manifest_fingerprint(manifest_path: &Path, app_version: &str) -> Option<StampEntry> {
    let meta = fs::metadata(manifest_path).ok()?;
    let modified = meta
        .modified()
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .unwrap_or_default();
    Some(StampEntry {
        app_version: app_version.to_string(),
        manifest_len: meta.len(),
        manifest_mtime_secs: modified.as_secs(),
        manifest_mtime_nanos: modified.subsec_nanos(),
    })
}

fn load_stamps(data_dir: &Path) -> BTreeMap<String, StampEntry> {
    fs::read_to_string(data_dir.join(STAMP_FILENAME))
        .ok()
        .and_then(|raw| serde_json::from_str(&raw).ok())
        .unwrap_or_default()
}

fn save_stamps(data_dir: &Path, stamps: &BTreeMap<String, StampEntry>) {
    if let Ok(body) = serde_json::to_string_pretty(stamps) {
        let tmp = data_dir.join(format!("{STAMP_FILENAME}.tmp"));
        if fs::write(&tmp, body).is_ok() {
            let _ = fs::rename(&tmp, data_dir.join(STAMP_FILENAME));
        }
    }
}

/// Discover every component directory under `resource_dir` (and `resource_dir/resources`)
/// containing a `bundle-manifest.json`.
pub fn discover_manifest_roots(resource_dir: &Path) -> Vec<PathBuf> {
    let mut roots: Vec<PathBuf> = Vec::new();
    let mut seen: HashSet<PathBuf> = HashSet::new();
    let scan_parents = [resource_dir.join("resources"), resource_dir.to_path_buf()];

    for parent in scan_parents {
        let Ok(entries) = fs::read_dir(&parent) else {
            continue;
        };
        for entry in entries.flatten() {
            let Ok(ft) = entry.file_type() else {
                continue;
            };
            if !ft.is_dir() || ft.is_symlink() {
                continue;
            }
            let dir = entry.path();
            if !dir.join(MANIFEST_FILENAME).is_file() {
                continue;
            }
            let key = fs::canonicalize(&dir).unwrap_or_else(|_| dir.clone());
            if seen.insert(key) {
                roots.push(dir);
            }
        }
    }
    roots.sort();
    roots
}

fn collect_entries_no_symlinks(root: &Path) -> (Vec<(PathBuf, String)>, Vec<PathBuf>) {
    let mut files: Vec<(PathBuf, String)> = Vec::new();
    let mut dirs: Vec<PathBuf> = Vec::new();
    let mut stack: Vec<(PathBuf, String)> = vec![(root.to_path_buf(), String::new())];

    while let Some((current, prefix)) = stack.pop() {
        let Ok(entries) = fs::read_dir(&current) else {
            continue;
        };
        for entry in entries.flatten() {
            let Ok(ft) = entry.file_type() else {
                continue;
            };
            let name = entry.file_name();
            let Some(name_str) = name.to_str() else {
                continue;
            };
            let rel = if prefix.is_empty() {
                name_str.to_string()
            } else {
                format!("{prefix}/{name_str}")
            };
            let path = entry.path();
            if ft.is_dir() && !ft.is_symlink() {
                dirs.push(path.clone());
                stack.push((path, rel));
            } else {
                // Regular files and symlinks (never followed).
                files.push((path, rel));
            }
        }
    }
    (files, dirs)
}

/// Prune straggler files and empty directories from all manifest-managed bundles under
/// `resource_dir`. Never panics and never fails startup on read-only installs.
pub fn prune_managed_bundles(
    resource_dir: &Path,
    data_dir: &Path,
    expected_app_version: &str,
) -> PruneReport {
    let mut report = PruneReport::default();
    let roots = discover_manifest_roots(resource_dir);
    if roots.is_empty() {
        return report;
    }

    let mut stamps = load_stamps(data_dir);
    let mut stamps_dirty = false;

    for root in roots {
        report.components_checked += 1;
        let manifest_path = root.join(MANIFEST_FILENAME);
        let raw = match fs::read_to_string(&manifest_path) {
            Ok(s) => s,
            Err(e) => {
                report.skipped.push(format!("{}: unreadable manifest ({e})", root.display()));
                continue;
            }
        };
        let manifest: BundleManifest = match serde_json::from_str(&raw) {
            Ok(m) => m,
            Err(e) => {
                report.skipped.push(format!("{}: invalid manifest JSON ({e})", root.display()));
                continue;
            }
        };
        let comp = if manifest.component.trim().is_empty() {
            root.file_name()
                .and_then(|n| n.to_str())
                .unwrap_or("unknown")
                .to_string()
        } else {
            manifest.component.trim().to_string()
        };

        if manifest.schema != SUPPORTED_SCHEMA {
            report.skipped.push(format!("{comp}: unsupported schema {}", manifest.schema));
            continue;
        }
        if manifest.app_version.trim() != expected_app_version.trim() {
            report.skipped.push(format!(
                "{comp}: manifest version {} != app version {}",
                manifest.app_version, expected_app_version
            ));
            continue;
        }
        if manifest.files.is_empty() {
            report.skipped.push(format!("{comp}: empty manifest"));
            continue;
        }

        let fp = manifest_fingerprint(&manifest_path, expected_app_version);
        if let Some(ref current_fp) = fp {
            if stamps.get(&comp) == Some(current_fp) {
                continue;
            }
        }

        let mut allowed: HashSet<String> = HashSet::with_capacity(manifest.files.len() + 2);
        let mut invalid_entry: Option<String> = None;
        for entry in &manifest.files {
            match normalize_key(entry) {
                Some(norm) => {
                    allowed.insert(norm);
                }
                None => {
                    invalid_entry = Some(entry.clone());
                    break;
                }
            }
        }
        if let Some(bad) = invalid_entry {
            report.skipped.push(format!("{comp}: unsafe manifest path {bad:?}"));
            continue;
        }

        // Anchor check: verify at least half of manifest files (and at least 1) exist
        // on disk so a misplaced/corrupt manifest can never wipe a directory.
        let present = manifest
            .files
            .iter()
            .filter(|rel| root.join(rel).exists())
            .count();
        let required = (manifest.files.len() / 2).max(1);
        if present < required {
            report.skipped.push(format!(
                "{comp}: anchor check failed ({present}/{} manifest files present)",
                manifest.files.len()
            ));
            continue;
        }

        if let Some(k) = normalize_key(MANIFEST_FILENAME) {
            allowed.insert(k);
        }
        if let Some(k) = normalize_key(".gitkeep") {
            allowed.insert(k);
        }

        let (disk_files, mut disk_dirs) = collect_entries_no_symlinks(&root);
        let mut comp_errors = 0usize;
        let mut read_only = false;

        for (file_path, rel) in disk_files {
            let Some(key) = normalize_key(&rel) else {
                continue;
            };
            if allowed.contains(&key) {
                continue;
            }
            match fs::remove_file(&file_path) {
                Ok(()) => report.files_removed += 1,
                Err(e) if e.kind() == ErrorKind::PermissionDenied => {
                    report.skipped.push(format!("{comp}: read-only install directory"));
                    read_only = true;
                    break;
                }
                Err(e) if e.kind() == ErrorKind::NotFound => {}
                Err(e) => {
                    comp_errors += 1;
                    report.errors.push(format!("{comp}: could not remove {rel}: {e}"));
                }
            }
        }

        if !read_only {
            // Prune empty subdirectories bottom-up (deepest paths first).
            disk_dirs.sort_by(|a, b| b.components().count().cmp(&a.components().count()));
            for dir in disk_dirs {
                if fs::remove_dir(&dir).is_ok() {
                    report.dirs_removed += 1;
                }
            }
            report.components_pruned += 1;
            if comp_errors == 0 {
                if let Some(current_fp) = fp {
                    stamps.insert(comp, current_fp);
                    stamps_dirty = true;
                }
            }
        }
    }

    if stamps_dirty {
        save_stamps(data_dir, &stamps);
    }
    report
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::sync::atomic::{AtomicU64, Ordering};

    static COUNTER: AtomicU64 = AtomicU64::new(1);

    fn temp_root(label: &str) -> PathBuf {
        let id = COUNTER.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir().join(format!(
            "mossdl-bundle-prune-{label}-{}-{id}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn write_file(path: &Path, content: &[u8]) {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent).unwrap();
        }
        fs::write(path, content).unwrap();
    }

    fn write_manifest(dir: &Path, component: &str, version: &str, files: &[&str]) {
        let body = json!({
            "schema": 1,
            "component": component,
            "app_version": version,
            "files": files,
        });
        write_file(
            &dir.join(MANIFEST_FILENAME),
            serde_json::to_string_pretty(&body).unwrap().as_bytes(),
        );
    }

    #[test]
    fn prunes_straggler_files_and_empty_dirs_across_simulated_upgrade() {
        let root = temp_root("upgrade");
        let res = root.join("res");
        let data = root.join("data");
        fs::create_dir_all(&data).unwrap();
        let eng = res.join("resources").join("transfer-engine");

        // v0.5.0 files + v0.5.1 files mixed together after an in-place NSIS upgrade.
        write_file(&eng.join("transfer-engine.exe"), b"new-exe");
        write_file(&eng.join("_internal").join("base_library.zip"), b"new-zip");
        write_file(&eng.join("_internal").join("lxml").join("etree.pyd"), b"old-lxml");
        write_file(&eng.join("_internal").join("yt_dlp").join("old_source.py"), b"old-py");
        write_file(&eng.join("_internal").join("yt_dlp").join("solver.js"), b"keep-js");
        write_manifest(
            &eng,
            "transfer-engine",
            "0.5.1",
            &[
                "transfer-engine.exe",
                "_internal/base_library.zip",
                "_internal/yt_dlp/solver.js",
            ],
        );

        let report = prune_managed_bundles(&res, &data, "0.5.1");
        assert_eq!(report.components_checked, 1);
        assert_eq!(report.components_pruned, 1);
        assert_eq!(report.files_removed, 2);
        assert_eq!(report.dirs_removed, 1); // empty `_internal/lxml` removed
        assert!(report.errors.is_empty());

        assert!(eng.join("transfer-engine.exe").is_file());
        assert!(eng.join("_internal").join("base_library.zip").is_file());
        assert!(eng.join("_internal").join("yt_dlp").join("solver.js").is_file());
        assert!(eng.join(MANIFEST_FILENAME).is_file());
        assert!(!eng.join("_internal").join("lxml").exists());
        assert!(!eng.join("_internal").join("yt_dlp").join("old_source.py").exists());

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn discovers_multiple_components_modularly_without_hardcoding() {
        let root = temp_root("modular");
        let res = root.join("res");
        let data = root.join("data");
        fs::create_dir_all(&data).unwrap();

        let eng = res.join("resources").join("transfer-engine");
        write_file(&eng.join("transfer-engine.exe"), b"exe");
        write_file(&eng.join("stale.dll"), b"stale");
        write_manifest(&eng, "transfer-engine", "0.5.1", &["transfer-engine.exe"]);

        let future = res.join("resources").join("future-helper");
        write_file(&future.join("helper.exe"), b"helper");
        write_file(&future.join("old-helper.pdb"), b"pdb");
        write_manifest(&future, "future-helper", "0.5.1", &["helper.exe"]);

        let report = prune_managed_bundles(&res, &data, "0.5.1");
        assert_eq!(report.components_checked, 2);
        assert_eq!(report.components_pruned, 2);
        assert_eq!(report.files_removed, 2);
        assert!(!eng.join("stale.dll").exists());
        assert!(!future.join("old-helper.pdb").exists());
        assert!(future.join("helper.exe").is_file());

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn skips_when_manifest_version_mismatches_app_version() {
        let root = temp_root("version-mismatch");
        let res = root.join("res");
        let data = root.join("data");
        fs::create_dir_all(&data).unwrap();
        let eng = res.join("resources").join("transfer-engine");
        write_file(&eng.join("transfer-engine.exe"), b"exe");
        write_file(&eng.join("extra.dll"), b"extra");
        write_manifest(&eng, "transfer-engine", "0.5.0", &["transfer-engine.exe"]);

        let report = prune_managed_bundles(&res, &data, "0.5.1");
        assert_eq!(report.components_pruned, 0);
        assert_eq!(report.files_removed, 0);
        assert!(eng.join("extra.dll").is_file());
        assert!(report.skipped.iter().any(|s| s.contains("0.5.0 != app version 0.5.1")));

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn skips_when_manifest_contains_unsafe_traversal_paths() {
        let root = temp_root("traversal");
        let res = root.join("res");
        let data = root.join("data");
        fs::create_dir_all(&data).unwrap();
        let eng = res.join("resources").join("transfer-engine");
        write_file(&eng.join("transfer-engine.exe"), b"exe");
        write_file(&eng.join("extra.dll"), b"extra");
        write_manifest(
            &eng,
            "transfer-engine",
            "0.5.1",
            &["transfer-engine.exe", "../outside.txt"],
        );

        let report = prune_managed_bundles(&res, &data, "0.5.1");
        assert_eq!(report.components_pruned, 0);
        assert!(eng.join("extra.dll").is_file());
        assert!(report.skipped.iter().any(|s| s.contains("unsafe manifest path")));

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn skips_when_anchor_check_fails_so_corrupt_manifest_never_wipes_dir() {
        let root = temp_root("anchor");
        let res = root.join("res");
        let data = root.join("data");
        fs::create_dir_all(&data).unwrap();
        let eng = res.join("resources").join("transfer-engine");
        write_file(&eng.join("real-binary.exe"), b"real");
        write_manifest(
            &eng,
            "transfer-engine",
            "0.5.1",
            &["missing-a.dll", "missing-b.dll", "missing-c.dll"],
        );

        let report = prune_managed_bundles(&res, &data, "0.5.1");
        assert_eq!(report.components_pruned, 0);
        assert_eq!(report.files_removed, 0);
        assert!(eng.join("real-binary.exe").is_file());
        assert!(report.skipped.iter().any(|s| s.contains("anchor check failed")));

        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn stamp_skips_repeat_boot_and_reruns_when_manifest_changes() {
        let root = temp_root("stamp");
        let res = root.join("res");
        let data = root.join("data");
        fs::create_dir_all(&data).unwrap();
        let eng = res.join("resources").join("transfer-engine");
        write_file(&eng.join("transfer-engine.exe"), b"exe");
        write_file(&eng.join("stale1.dll"), b"stale1");
        write_manifest(&eng, "transfer-engine", "0.5.1", &["transfer-engine.exe"]);

        let first = prune_managed_bundles(&res, &data, "0.5.1");
        assert_eq!(first.files_removed, 1);

        // Repeat boot with unchanged manifest is a fast-path no-op.
        write_file(&eng.join("manual-drop.txt"), b"x");
        let second = prune_managed_bundles(&res, &data, "0.5.1");
        assert_eq!(second.components_pruned, 0);
        assert_eq!(second.files_removed, 0);
        assert!(eng.join("manual-drop.txt").is_file());

        // Upgrading to 0.5.2 writes a new manifest -> pruner runs again automatically.
        write_file(&eng.join("new-lib.dll"), b"new");
        write_manifest(
            &eng,
            "transfer-engine",
            "0.5.2",
            &["transfer-engine.exe", "new-lib.dll"],
        );
        let third = prune_managed_bundles(&res, &data, "0.5.2");
        assert_eq!(third.components_pruned, 1);
        assert_eq!(third.files_removed, 1);
        assert!(!eng.join("manual-drop.txt").exists());
        assert!(eng.join("new-lib.dll").is_file());

        let _ = fs::remove_dir_all(&root);
    }

    #[cfg(windows)]
    #[test]
    fn handles_case_insensitive_paths_on_windows() {
        let root = temp_root("win-case");
        let res = root.join("res");
        let data = root.join("data");
        fs::create_dir_all(&data).unwrap();
        let eng = res.join("resources").join("transfer-engine");
        write_file(&eng.join("Transfer-Engine.EXE"), b"exe");
        write_manifest(&eng, "transfer-engine", "0.5.1", &["transfer-engine.exe"]);

        let report = prune_managed_bundles(&res, &data, "0.5.1");
        assert_eq!(report.files_removed, 0);
        assert!(eng.join("Transfer-Engine.EXE").is_file());

        let _ = fs::remove_dir_all(&root);
    }
}

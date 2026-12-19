//! Native filesystem helpers for the Rust Control Plane:
//! - Volume free space (`GetDiskFreeSpaceExW` on Windows, `fs2` cross-platform)
//! - Volume filesystem name (`GetVolumeInformationW` on Windows)
//! - Safe Recycle Bin (`SHFileOperationW`) and symlink-safe permanent deletion

use std::collections::HashSet;
use std::path::{Path, PathBuf};

/// Walk up from `path` until an existing ancestor is found.
fn existing_ancestor(path: &Path) -> Option<PathBuf> {
    let mut cur = Some(path);
    while let Some(p) = cur {
        if p.exists() {
            return Some(p.to_path_buf());
        }
        cur = p.parent();
    }
    None
}

/// Canonical volume root key used to group disk-space reservations on the same drive.
pub fn volume_root_key(path: &Path) -> String {
    let target = existing_ancestor(path).unwrap_or_else(|| path.to_path_buf());
    #[cfg(windows)]
    {
        use windows_sys::Win32::Storage::FileSystem::GetVolumePathNameW;
        let wide_path = to_wide(&target);
        let mut vol_root = vec![0u16; 512];
        let got_root = unsafe {
            GetVolumePathNameW(
                wide_path.as_ptr(),
                vol_root.as_mut_ptr(),
                vol_root.len() as u32,
            )
        };
        if got_root != 0 {
            let root = from_wide(&vol_root);
            if !root.is_empty() {
                return root.to_ascii_uppercase();
            }
        }
        return target
            .to_string_lossy()
            .chars()
            .take(3)
            .collect::<String>()
            .to_ascii_uppercase();
    }
    #[cfg(not(windows))]
    {
        target
            .ancestors()
            .last()
            .map(|p| p.to_string_lossy().into_owned())
            .unwrap_or_else(|| "/".to_string())
    }
}

/// Available free bytes for the caller on the volume containing `path`.
pub fn volume_free_bytes(path: &Path) -> Option<u64> {
    let target = existing_ancestor(path)?;
    #[cfg(windows)]
    {
        use windows_sys::Win32::Storage::FileSystem::GetDiskFreeSpaceExW;
        let wide = to_wide(&target);
        let mut free_caller: u64 = 0;
        let ok = unsafe {
            GetDiskFreeSpaceExW(
                wide.as_ptr(),
                &mut free_caller,
                std::ptr::null_mut(),
                std::ptr::null_mut(),
            )
        };
        (ok != 0).then_some(free_caller)
    }
    #[cfg(not(windows))]
    {
        fs2::available_space(&target).ok()
    }
}

/// Filesystem name (e.g. `"NTFS"`, `"FAT32"`, `"exFAT"`) for the volume containing `path`.
pub fn volume_fs_name(path: &Path) -> Option<String> {
    #[cfg(windows)]
    {
        use windows_sys::Win32::Storage::FileSystem::{GetVolumeInformationW, GetVolumePathNameW};
        let target = existing_ancestor(path)?;
        let wide_path = to_wide(&target);
        let mut vol_root = vec![0u16; 512];
        let got_root = unsafe {
            GetVolumePathNameW(
                wide_path.as_ptr(),
                vol_root.as_mut_ptr(),
                vol_root.len() as u32,
            )
        };
        if got_root == 0 {
            return None;
        }
        let mut fs_buf = [0u16; 128];
        let ok = unsafe {
            GetVolumeInformationW(
                vol_root.as_ptr(),
                std::ptr::null_mut(),
                0,
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                std::ptr::null_mut(),
                fs_buf.as_mut_ptr(),
                fs_buf.len() as u32,
            )
        };
        if ok == 0 {
            return None;
        }
        let name = from_wide(&fs_buf);
        (!name.is_empty()).then_some(name)
    }
    #[cfg(not(windows))]
    {
        let _ = path;
        None
    }
}

/// Send `paths` to the Windows Recycle Bin when `to_recycle_bin == true` (Windows only),
/// or permanently delete them without following symlinks/junctions.
/// Non-existent paths are silently skipped. Returns the number of existing top-level items removed.
pub fn recycle_or_delete_paths(paths: &[PathBuf], to_recycle_bin: bool) -> Result<usize, String> {
    let mut seen: HashSet<PathBuf> = HashSet::new();
    let existing: Vec<PathBuf> = paths
        .iter()
        .filter(|p| !p.as_os_str().is_empty())
        .filter(|p| std::fs::symlink_metadata(p).is_ok())
        .filter(|p| seen.insert((*p).clone()))
        .cloned()
        .collect();
    if existing.is_empty() {
        return Ok(0);
    }

    #[cfg(windows)]
    if to_recycle_bin {
        return recycle_paths_windows(&existing);
    }

    let _ = to_recycle_bin;
    let mut removed = 0usize;
    for path in &existing {
        delete_single_no_follow(path)?;
        removed += 1;
    }
    Ok(removed)
}

#[cfg(windows)]
fn recycle_paths_windows(paths: &[PathBuf]) -> Result<usize, String> {
    use windows_sys::Win32::UI::Shell::{
        SHFileOperationW, FOF_ALLOWUNDO, FOF_NOCONFIRMATION, FOF_NOERRORUI, FOF_SILENT, FO_DELETE,
        SHFILEOPSTRUCTW,
    };

    // SHFileOperationW expects standard Win32 backslash paths (no `\\?\` prefix),
    // NUL-separated and terminated by an extra NUL.
    let mut wide_list: Vec<u16> = Vec::new();
    for p in paths {
        let abs = if p.is_absolute() {
            p.clone()
        } else {
            std::env::current_dir().map(|c| c.join(p)).unwrap_or_else(|_| p.clone())
        };
        let norm = normalize_shell_path(&abs);
        wide_list.extend(norm.encode_utf16());
        wide_list.push(0);
    }
    wide_list.push(0);

    let mut op = SHFILEOPSTRUCTW {
        hwnd: std::ptr::null_mut(),
        wFunc: FO_DELETE,
        pFrom: wide_list.as_ptr(),
        pTo: std::ptr::null(),
        fFlags: (FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI) as u16,
        fAnyOperationsAborted: 0,
        hNameMappings: std::ptr::null_mut(),
        lpszProgressTitle: std::ptr::null(),
    };
    let ret = unsafe { SHFileOperationW(&mut op) };
    if ret != 0 {
        return Err(format!("SHFileOperationW(FO_DELETE) failed with code 0x{ret:x}"));
    }
    if op.fAnyOperationsAborted != 0 {
        return Err("Recycle Bin operation was aborted".into());
    }
    Ok(paths.len())
}

fn delete_single_no_follow(path: &Path) -> Result<(), String> {
    let meta = match std::fs::symlink_metadata(path) {
        Ok(m) => m,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(()),
        Err(e) => return Err(format!("stat {} failed: {e}", path.display())),
    };

    if is_symlink_or_reparse(&meta) {
        return unlink_link_only(path, &meta);
    }

    if meta.is_file() {
        clear_readonly(path, &meta);
        return std::fs::remove_file(path)
            .map_err(|e| format!("remove file {} failed: {e}", path.display()));
    }

    if meta.is_dir() {
        let entries = std::fs::read_dir(path)
            .map_err(|e| format!("read_dir {} failed: {e}", path.display()))?;
        for entry in entries {
            let entry = entry.map_err(|e| format!("dir entry error in {}: {e}", path.display()))?;
            delete_single_no_follow(&entry.path())?;
        }
        clear_readonly(path, &meta);
        return std::fs::remove_dir(path)
            .map_err(|e| format!("remove dir {} failed: {e}", path.display()));
    }

    std::fs::remove_file(path).map_err(|e| format!("remove {} failed: {e}", path.display()))
}

fn is_symlink_or_reparse(meta: &std::fs::Metadata) -> bool {
    if meta.file_type().is_symlink() {
        return true;
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        const FILE_ATTRIBUTE_REPARSE_POINT: u32 = 0x0400;
        meta.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0
    }
    #[cfg(not(windows))]
    {
        false
    }
}

fn unlink_link_only(path: &Path, meta: &std::fs::Metadata) -> Result<(), String> {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        const FILE_ATTRIBUTE_DIRECTORY: u32 = 0x0010;
        if meta.file_attributes() & FILE_ATTRIBUTE_DIRECTORY != 0 {
            return std::fs::remove_dir(path)
                .map_err(|e| format!("remove directory link {} failed: {e}", path.display()));
        }
    }
    #[cfg(not(windows))]
    {
        let _ = meta;
    }
    std::fs::remove_file(path).map_err(|e| format!("remove link {} failed: {e}", path.display()))
}

fn clear_readonly(path: &Path, meta: &std::fs::Metadata) {
    let mut perms = meta.permissions();
    if perms.readonly() {
        perms.set_readonly(false);
        let _ = std::fs::set_permissions(path, perms);
    }
}

#[cfg(windows)]
fn normalize_shell_path(path: &Path) -> String {
    let raw = path.to_string_lossy().replace('/', "\\");
    if let Some(rest) = raw.strip_prefix(r"\\?\UNC\") {
        format!(r"\\{rest}")
    } else if let Some(rest) = raw.strip_prefix(r"\\?\") {
        rest.to_string()
    } else {
        raw
    }
}

#[cfg(windows)]
fn to_wide(s: impl AsRef<std::ffi::OsStr>) -> Vec<u16> {
    use std::os::windows::ffi::OsStrExt;
    s.as_ref().encode_wide().chain(std::iter::once(0)).collect()
}

#[cfg(windows)]
fn from_wide(buf: &[u16]) -> String {
    let len = buf.iter().position(|&c| c == 0).unwrap_or(buf.len());
    String::from_utf16_lossy(&buf[..len])
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    static SEQ: AtomicU64 = AtomicU64::new(0);

    fn make_temp_dir(label: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!(
            "mossdl_win_fs_{label}_{}_{}",
            std::process::id(),
            SEQ.fetch_add(1, Ordering::Relaxed)
        ));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn volume_free_bytes_reports_positive_space_on_temp_dir() {
        let tmp = std::env::temp_dir();
        let free = volume_free_bytes(&tmp);
        assert!(free.is_some_and(|b| b > 0), "expected positive free space, got {free:?}");

        // Non-existent child path resolves via its existing parent.
        let future_child = tmp.join("mossdl_nonexistent_subdir_check_12345");
        let free_child = volume_free_bytes(&future_child);
        assert!(free_child.is_some_and(|b| b > 0));

        #[cfg(windows)]
        {
            let fs = volume_fs_name(&tmp);
            assert!(fs.as_deref().is_some_and(|name| !name.is_empty()), "expected fs name, got {fs:?}");
        }
    }

    #[test]
    fn permanent_delete_removes_files_dirs_and_skips_missing() {
        let dir = make_temp_dir("perm");
        let f1 = dir.join("a.bin");
        let sub = dir.join("nested");
        std::fs::create_dir_all(&sub).unwrap();
        let f2 = sub.join("b.bin");
        std::fs::write(&f1, b"hello").unwrap();
        std::fs::write(&f2, b"world").unwrap();
        let missing = dir.join("does_not_exist.bin");

        let count = recycle_or_delete_paths(&[f1.clone(), sub.clone(), missing], false).unwrap();
        assert_eq!(count, 2);
        assert!(!f1.exists());
        assert!(!sub.exists());
        let _ = std::fs::remove_dir_all(&dir);
    }
}

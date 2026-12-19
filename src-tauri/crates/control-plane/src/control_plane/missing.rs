//! Drive-safe missing-file detection for completed downloads ("Delete Missing").
//!
//! A completed download is reported missing **only when its parent directory
//! still exists**. Files stored on an unplugged USB drive or offline network
//! share are never falsely flagged as deleted.

use std::path::{Path, PathBuf};

/// Filter `(task_id, file_path)` pairs down to task IDs whose file is missing
/// while its parent directory is still present on disk.
pub fn find_missing_task_ids(items: &[(String, PathBuf)]) -> Vec<String> {
    items
        .iter()
        .filter(|(_, path)| is_confirmed_missing(path))
        .map(|(id, _)| id.clone())
        .collect()
}

/// Returns `true` strictly when `path`'s parent directory exists AND `path`
/// itself does not exist.
pub fn is_confirmed_missing(path: &Path) -> bool {
    let Some(parent) = path.parent() else {
        return false;
    };
    if parent.as_os_str().is_empty() || !parent.is_dir() {
        return false;
    }
    !path.exists()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn flags_only_missing_files_whose_parent_dir_exists() {
        let dir = std::env::temp_dir().join(format!("mossdl_missing_{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let present = dir.join("present.bin");
        let gone = dir.join("gone.bin");
        let offline_drive = dir.join("unplugged_mount").join("movie.mkv");
        std::fs::write(&present, b"ok").unwrap();

        let missing = find_missing_task_ids(&[
            ("t1".into(), present),
            ("t2".into(), gone),
            ("t3".into(), offline_drive),
        ]);
        assert_eq!(missing, vec!["t2".to_string()]);
        let _ = std::fs::remove_dir_all(&dir);
    }
}

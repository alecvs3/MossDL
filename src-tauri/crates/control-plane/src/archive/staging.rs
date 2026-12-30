//! The folder `archive-worker` writes to until everything is there, and the archive afterwards.

use super::STAGING_PREFIX;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

/// Kept equal to `safe_job_id` in `archive-worker`.
pub(crate) fn safe_job_id(job_id: &str) -> String {
    job_id.chars().map(|c| if c.is_ascii_alphanumeric() { c } else { '_' }).collect()
}

/// Beside the output folder, one per job.
fn folder(output: &Path, job_id: &str) -> Option<PathBuf> {
    Some(output.parent()?.join(format!("{STAGING_PREFIX}{}", safe_job_id(job_id))))
}

/// Try again for a moment while a virus scanner or the ending worker holds a file.
fn retried(mut act: impl FnMut() -> std::io::Result<()>) -> Result<(), String> {
    let mut wait = 25;
    loop {
        match act() {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(()),
            Err(e) if wait > 800 => return Err(e.to_string()),
            Err(_) => std::thread::sleep(Duration::from_millis(wait)),
            Ok(()) => return Ok(()),
        }
        wait *= 2;
    }
}

/// Remove what one job left unfinished. Nothing else is touched: only the folder with the job's own
/// name, and never through a link.
pub(crate) fn remove(output: &Path, job_id: &str) -> Result<(), String> {
    let Some(folder) = folder(output, job_id) else { return Ok(()) };
    retried(|| {
        if folder.symlink_metadata()?.is_dir() {
            // Verbatim, so that long paths inside can be deleted on Windows too.
            fs::remove_dir_all(folder.canonicalize()?)
        } else {
            Err(std::io::Error::other("not a folder"))
        }
    })
}

pub(crate) fn remove_source(archive: &Path) -> Result<(), String> {
    retried(|| fs::remove_file(archive))
}

pub(crate) fn bytes(output: &Path, job_id: &str) -> u64 {
    folder(output, job_id).map_or(0, |folder| size(&folder, 0))
}

fn size(path: &Path, depth: u32) -> u64 {
    if depth > 6 {
        return 0;
    }
    fs::read_dir(path).into_iter().flatten().flatten().fold(0u64, |total, entry| {
        total.saturating_add(match entry.metadata() {
            Ok(meta) if meta.is_file() => meta.len(),
            Ok(meta) if meta.is_dir() => size(&entry.path(), depth + 1),
            _ => 0,
        })
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_jobs_own_folder_is_removed() {
        let root = std::env::temp_dir().join(format!("mossdl-staging-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        let output = root.join("out");
        let ours = root.join(".transfer-archive-staging-arc_t_1");
        let other = root.join(".transfer-archive-staging-arc_t_2");
        for folder in [&output, &ours.join("deep"), &other] {
            fs::create_dir_all(folder).unwrap();
            fs::write(folder.join("file"), b"1234").unwrap();
        }
        assert_eq!(bytes(&output, "arc-t-1"), 4);
        remove(&output, "arc-t-1").unwrap();
        remove(&output, "arc-t-1").unwrap();
        assert!(!ours.exists() && other.join("file").is_file() && output.join("file").is_file());

        fs::write(&ours, b"a file of the user").unwrap();
        assert!(remove(&output, "arc-t-1").is_err());
        assert!(ours.is_file());
        fs::remove_dir_all(root).unwrap();
    }
}

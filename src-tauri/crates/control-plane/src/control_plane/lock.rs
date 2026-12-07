//! OS-level exclusive instance lock matching `engine/db.py:EngineInstanceLock`.

use fs2::FileExt;
use serde_json::{json, Value};
use std::fs::{self, File, OpenOptions};
use std::io::{Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

/// Exact lock filename used by `EngineService` in `engine/service.py`.
pub const ENGINE_LOCK_FILENAME: &str = "engine.lock";

/// Non-blocking exclusive OS file lock guarding a MossDL data directory.
#[derive(Debug)]
pub struct EngineInstanceLock {
    path: PathBuf,
    file: Option<File>,
    is_primary: bool,
}

impl EngineInstanceLock {
    /// Acquire `<data_dir>/engine.lock`.
    pub fn acquire_in_dir(data_dir: impl AsRef<Path>) -> Result<Self, String> {
        Self::acquire(data_dir.as_ref().join(ENGINE_LOCK_FILENAME))
    }

    /// Acquire an exclusive non-blocking lock on `lock_path`.
    pub fn acquire(lock_path: impl AsRef<Path>) -> Result<Self, String> {
        let path = lock_path.as_ref().to_path_buf();
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)
                .map_err(|e| format!("failed to create lock directory {}: {e}", parent.display()))?;
        }
        let mut file = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(&path)
            .map_err(|e| format!("failed to open lock file {}: {e}", path.display()))?;

        if let Err(err) = file.try_lock_exclusive() {
            let holder = read_holder_info(&path);
            let parent = path
                .parent()
                .map(|p| p.display().to_string())
                .unwrap_or_else(|| path.display().to_string());
            let detail = if holder.is_empty() {
                String::new()
            } else {
                format!(" (held by {holder})")
            };
            return Err(format!(
                "Another MossDL engine instance already owns {parent}{detail}: {err}"
            ));
        }

        let started_at = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs_f64())
            .unwrap_or(0.0);
        let payload = json!({
            "pid": std::process::id(),
            "started_at": started_at,
        })
        .to_string();

        let _ = file.set_len(0);
        let _ = file.seek(SeekFrom::Start(0));
        let _ = file.write_all(payload.as_bytes());
        let _ = file.flush();

        Ok(Self {
            path,
            file: Some(file),
            is_primary: true,
        })
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn is_primary(&self) -> bool {
        self.is_primary
    }

    /// Release the underlying OS file lock explicitly.
    pub fn release(&mut self) {
        self.is_primary = false;
        if let Some(file) = self.file.take() {
            let _ = file.unlock();
        }
    }
}

impl Drop for EngineInstanceLock {
    fn drop(&mut self) {
        self.release();
    }
}

fn read_holder_info(path: &Path) -> String {
    let Ok(raw) = fs::read_to_string(path) else {
        return String::new();
    };
    let Ok(val) = serde_json::from_str::<Value>(raw.trim()) else {
        return String::new();
    };
    match val.get("pid").and_then(Value::as_u64) {
        Some(pid) => format!("PID {pid}"),
        None => String::new(),
    }
}

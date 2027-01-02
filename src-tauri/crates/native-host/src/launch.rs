//! Only an explicit, versioned hello may start the desktop app. The host
//! never accepts an executable, arguments or a URL from a browser frame.
use super::{connect_bridge, log_diag, PROTOCOL_VERSION};
use serde_json::Value;
use std::fs::{self, OpenOptions, TryLockError};
use std::net::TcpStream;
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

const STARTUP_TIMEOUT: Duration = Duration::from_secs(12);
const PROBE_INTERVAL: Duration = Duration::from_millis(100);

pub fn requested(frame: &[u8]) -> bool {
    let Ok(msg) = serde_json::from_slice::<Value>(frame) else {
        return false;
    };
    let valid = |v: &Value| {
        v.as_str()
            .is_some_and(|s| !s.trim().is_empty() && s.len() <= 128)
    };
    msg["version"] == PROTOCOL_VERSION
        && msg["type"] == "hello"
        && msg["launch_app"] == true
        && valid(&msg["request_id"])
        && valid(&msg["origin"]["extension_origin"])
}

#[cfg(target_os = "macos")]
fn desktop_command(host: &Path) -> Result<Command, String> {
    let bundle = host
        .ancestors()
        .find(|p| {
            p.extension().is_some_and(|ext| ext == "app")
                && p.join("Contents/MacOS/MossDL").is_file()
        })
        .ok_or("native host is outside the installed MossDL.app")?;
    // LaunchServices reuses a running instance. Background launches can
    // suppress activation during the first AppKit run loop.
    let mut cmd = Command::new("/usr/bin/open");
    cmd.arg(bundle);
    Ok(cmd)
}

#[cfg(not(target_os = "macos"))]
fn desktop_command(host: &Path) -> Result<Command, String> {
    #[cfg(target_os = "windows")]
    let desktop = host.ancestors().nth(3).map(|dir| dir.join("MossDL.exe"));
    #[cfg(not(target_os = "windows"))]
    let desktop = host
        .ancestors()
        .find(|p| p.ends_with("lib"))
        .and_then(Path::parent)
        .map(|prefix| prefix.join("bin/MossDL"));
    desktop
        .filter(|p| p.is_file())
        .map(Command::new)
        .ok_or_else(|| "installed MossDL executable unavailable".into())
}

fn start_desktop() -> Result<Child, String> {
    let host = std::env::current_exe().map_err(|e| e.to_string())?;
    desktop_command(&host)?
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|e| format!("desktop launch failed: {e}"))
}

pub fn connect(data_dir: &Path) -> Result<TcpStream, String> {
    wait_for_bridge(data_dir, STARTUP_TIMEOUT, start_desktop)
}

fn wait_for_bridge(
    data_dir: &Path,
    timeout: Duration,
    start: impl FnOnce() -> Result<Child, String>,
) -> Result<TcpStream, String> {
    let deadline = Instant::now() + timeout;
    fs::create_dir_all(data_dir).map_err(|e| e.to_string())?;
    let lock = OpenOptions::new()
        .create(true)
        .truncate(false)
        .write(true)
        .open(data_dir.join("browser_launch.lock"))
        .map_err(|e| e.to_string())?;
    let mut start = match lock.try_lock() {
        Ok(()) => Some(start),
        Err(TryLockError::WouldBlock) => None,
        Err(e) => return Err(format!("launch lock failed: {e}")),
    };
    let mut child = None::<Child>;
    loop {
        // Re-read the file on each probe. A stale port or token must never
        // receive a capture, even if a different service is listening there.
        let reason = match connect_bridge(data_dir, deadline) {
            Ok((stream, _)) => return Ok(stream),
            Err(reason) => reason,
        };
        if Instant::now() >= deadline {
            return Err(format!("desktop startup timed out: {reason}"));
        }
        if let Some(launch) = start.take() {
            log_diag(data_dir, "explicit hello requested desktop startup");
            child = Some(launch()?);
        }
        if let Some(process) = child.as_mut() {
            if let Some(status) = process.try_wait().map_err(|e| e.to_string())? {
                if !status.success() {
                    return Err(format!("desktop launcher exited with {status}"));
                }
                child = None;
            }
        }
        std::thread::sleep(PROBE_INTERVAL.min(deadline.saturating_duration_since(Instant::now())));
    }
}

#[cfg(test)]
#[path = "launch_tests.rs"]
mod tests;

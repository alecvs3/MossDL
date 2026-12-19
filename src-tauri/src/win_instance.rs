//! Data-dir-scoped single-instance mutex + local named pipe (`\\.\pipe\MossDL-<hash>`).
//!
//! Scoping by username + active `data_dir` guarantees that debug (`-dev`) and
//! production instances never collide, while a second launch in the same scope
//! forwards its CLI arguments/URLs to the running instance and exits promptly.

use std::path::{Path, PathBuf};

/// Compute deterministic `(mutex_name, pipe_name)` scoped to the current user and `data_dir`.
pub fn scoped_names(data_dir: &Path) -> (String, String) {
    let user = std::env::var("USERNAME")
        .or_else(|_| std::env::var("USER"))
        .unwrap_or_else(|_| "user".into());
    scoped_names_for_user(&user, data_dir)
}

fn scoped_names_for_user(user: &str, data_dir: &Path) -> (String, String) {
    let normalized = data_dir
        .to_string_lossy()
        .replace('/', "\\")
        .trim_end_matches('\\')
        .to_ascii_lowercase();
    let hash = fnv1a_64(&format!("{}|{}", user.to_ascii_lowercase(), normalized));
    (
        format!("Local\\MossDL-{hash:016x}"),
        format!(r"\\.\pipe\MossDL-{hash:016x}"),
    )
}

fn fnv1a_64(input: &str) -> u64 {
    let mut hash: u64 = 0xcbf29ce484222325;
    for byte in input.as_bytes() {
        hash ^= u64::from(*byte);
        hash = hash.wrapping_mul(0x100000001b3);
    }
    hash
}

/// Resolve the active `data_dir` early (before `tauri::Builder`) so a second launch
/// exits in milliseconds without initializing WebView2.
pub fn resolve_early_data_dir() -> PathBuf {
    #[cfg(debug_assertions)]
    {
        if let Some(override_dir) = std::env::var_os("MOSSDL_DEV_DATA_DIR").filter(|v| !v.is_empty()) {
            return PathBuf::from(override_dir);
        }
    }
    let base = default_app_data_root().join("ai.transfer.manager");
    #[cfg(debug_assertions)]
    {
        let use_prod = std::env::var("MOSSDL_USE_PROD_DATA_DIR")
            .ok()
            .map(|v| matches!(v.trim().to_ascii_lowercase().as_str(), "1" | "true" | "yes"))
            .unwrap_or(false);
        if !use_prod {
            return base.with_file_name("ai.transfer.manager-dev");
        }
    }
    base
}

fn default_app_data_root() -> PathBuf {
    #[cfg(windows)]
    {
        std::env::var_os("APPDATA")
            .map(PathBuf::from)
            .unwrap_or_else(std::env::temp_dir)
    }
    #[cfg(target_os = "macos")]
    {
        std::env::var_os("HOME")
            .map(|h| PathBuf::from(h).join("Library/Application Support"))
            .unwrap_or_else(std::env::temp_dir)
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        std::env::var_os("XDG_DATA_HOME")
            .map(PathBuf::from)
            .or_else(|| std::env::var_os("HOME").map(|h| PathBuf::from(h).join(".local/share")))
            .unwrap_or_else(std::env::temp_dir)
    }
}

pub enum InstanceRole {
    Primary(InstanceGuard),
    Forwarded,
}

#[cfg(windows)]
pub struct InstanceGuard(isize);

#[cfg(windows)]
impl Drop for InstanceGuard {
    fn drop(&mut self) {
        if self.0 != 0 {
            unsafe {
                windows_sys::Win32::Foundation::CloseHandle(
                    self.0 as windows_sys::Win32::Foundation::HANDLE,
                );
            }
        }
    }
}

#[cfg(not(windows))]
pub struct InstanceGuard;

/// Acquire the scoped instance mutex. If another instance already owns it, forward
/// `args` over the scoped named pipe and return `InstanceRole::Forwarded`.
#[cfg(windows)]
pub fn acquire(data_dir: &Path, args: &[String]) -> InstanceRole {
    use windows_sys::Win32::Foundation::{CloseHandle, GetLastError, ERROR_ALREADY_EXISTS};
    use windows_sys::Win32::System::Threading::CreateMutexW;

    let (mutex_name, pipe_name) = scoped_names(data_dir);
    let wide_mutex = to_wide(&mutex_name);
    let handle = unsafe { CreateMutexW(std::ptr::null(), 0, wide_mutex.as_ptr()) };
    if handle.is_null() {
        return InstanceRole::Primary(InstanceGuard(0));
    }
    if unsafe { GetLastError() } == ERROR_ALREADY_EXISTS {
        let payload = serde_json::to_string(args).unwrap_or_else(|_| "[]".into());
        for _ in 0..30 {
            if send_pipe(&pipe_name, &payload) {
                unsafe { CloseHandle(handle) };
                return InstanceRole::Forwarded;
            }
            std::thread::sleep(std::time::Duration::from_millis(50));
        }
        // Fallback: surface any existing window by title if pipe is unreachable.
        let title = to_wide("MossDL");
        let existing = unsafe {
            windows_sys::Win32::UI::WindowsAndMessaging::FindWindowW(
                std::ptr::null(),
                title.as_ptr(),
            )
        };
        if !existing.is_null() {
            crate::win_shell::bring_to_front(existing as isize);
            unsafe { CloseHandle(handle) };
            return InstanceRole::Forwarded;
        }
        return InstanceRole::Primary(InstanceGuard(handle as isize));
    }
    InstanceRole::Primary(InstanceGuard(handle as isize))
}

#[cfg(not(windows))]
pub fn acquire(_data_dir: &Path, _args: &[String]) -> InstanceRole {
    InstanceRole::Primary(InstanceGuard)
}

/// Start listening on the scoped named pipe (`PIPE_REJECT_REMOTE_CLIENTS`) and invoke
/// `on_args` with each forwarded argument vector from secondary launches.
#[cfg(windows)]
pub fn serve(data_dir: &Path, on_args: impl Fn(Vec<String>) + Send + Sync + 'static) {
    use std::sync::Arc;
    use windows_sys::Win32::Foundation::{CloseHandle, INVALID_HANDLE_VALUE};
    use windows_sys::Win32::Storage::FileSystem::{
        ReadFile, FILE_FLAG_FIRST_PIPE_INSTANCE, PIPE_ACCESS_INBOUND,
    };
    use windows_sys::Win32::System::Pipes::{
        ConnectNamedPipe, CreateNamedPipeW, DisconnectNamedPipe, PIPE_READMODE_BYTE,
        PIPE_REJECT_REMOTE_CLIENTS, PIPE_TYPE_BYTE, PIPE_UNLIMITED_INSTANCES, PIPE_WAIT,
    };

    let (_, pipe_name) = scoped_names(data_dir);
    let callback = Arc::new(on_args);
    let _ = std::thread::Builder::new()
        .name("mossdl-instance-pipe".into())
        .spawn(move || {
            let wide_pipe = to_wide(&pipe_name);
            let make_pipe = |first: bool| unsafe {
                let open_mode = if first {
                    PIPE_ACCESS_INBOUND | FILE_FLAG_FIRST_PIPE_INSTANCE
                } else {
                    PIPE_ACCESS_INBOUND
                };
                CreateNamedPipeW(
                    wide_pipe.as_ptr(),
                    open_mode,
                    PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT | PIPE_REJECT_REMOTE_CLIENTS,
                    PIPE_UNLIMITED_INSTANCES,
                    0,
                    64 * 1024,
                    0,
                    std::ptr::null(),
                )
            };
            let mut listening = make_pipe(true);
            for _ in 0..20 {
                if !listening.is_null() && listening != INVALID_HANDLE_VALUE {
                    break;
                }
                std::thread::sleep(std::time::Duration::from_millis(100));
                listening = make_pipe(true);
            }
            loop {
                let pipe = listening;
                if pipe.is_null() || pipe == INVALID_HANDLE_VALUE {
                    return;
                }
                unsafe {
                    let _ = ConnectNamedPipe(pipe, std::ptr::null_mut());
                }
                // Create the next pipe instance immediately so rapid launches never see ENOENT.
                listening = make_pipe(false);
                let raw = pipe as isize;
                let cb = Arc::clone(&callback);
                std::thread::spawn(move || unsafe {
                    let h = raw as windows_sys::Win32::Foundation::HANDLE;
                    let mut buf = [0u8; 4096];
                    let mut total = Vec::new();
                    loop {
                        let mut read = 0u32;
                        let ok = ReadFile(
                            h,
                            buf.as_mut_ptr(),
                            buf.len() as u32,
                            &mut read,
                            std::ptr::null_mut(),
                        );
                        if ok == 0 || read == 0 {
                            break;
                        }
                        total.extend_from_slice(&buf[..read as usize]);
                        if total.len() > 64 * 1024 {
                            break;
                        }
                    }
                    DisconnectNamedPipe(h);
                    CloseHandle(h);
                    for line in String::from_utf8_lossy(&total).lines() {
                        let parsed = serde_json::from_str::<Vec<String>>(line)
                            .unwrap_or_else(|_| vec![line.to_string()]);
                        cb(parsed);
                    }
                });
            }
        });
}

#[cfg(not(windows))]
pub fn serve(_data_dir: &Path, _on_args: impl Fn(Vec<String>) + Send + Sync + 'static) {}

#[cfg(windows)]
fn send_pipe(pipe_name: &str, payload: &str) -> bool {
    use windows_sys::Win32::Foundation::{
        CloseHandle, GetLastError, ERROR_PIPE_BUSY, GENERIC_WRITE, INVALID_HANDLE_VALUE,
    };
    use windows_sys::Win32::Storage::FileSystem::{CreateFileW, WriteFile, OPEN_EXISTING};
    use windows_sys::Win32::System::Pipes::WaitNamedPipeW;

    let wide = to_wide(pipe_name);
    let mut tries = 0u32;
    let handle = loop {
        let h = unsafe {
            CreateFileW(
                wide.as_ptr(),
                GENERIC_WRITE,
                0,
                std::ptr::null(),
                OPEN_EXISTING,
                0,
                std::ptr::null_mut(),
            )
        };
        if !h.is_null() && h != INVALID_HANDLE_VALUE {
            break h;
        }
        if unsafe { GetLastError() } == ERROR_PIPE_BUSY && tries < 5 {
            tries += 1;
            unsafe { WaitNamedPipeW(wide.as_ptr(), 200) };
            continue;
        }
        return false;
    };
    let mut bytes = payload.as_bytes().to_vec();
    bytes.push(b'\n');
    let mut written = 0u32;
    let ok = unsafe {
        WriteFile(
            handle,
            bytes.as_ptr(),
            bytes.len() as u32,
            &mut written,
            std::ptr::null_mut(),
        )
    };
    unsafe { CloseHandle(handle) };
    ok != 0 && written as usize == bytes.len()
}

#[cfg(windows)]
fn to_wide(s: &str) -> Vec<u16> {
    s.encode_utf16().chain(std::iter::once(0)).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn dev_and_prod_data_dirs_get_distinct_scoped_names() {
        let (m_prod, p_prod) =
            scoped_names_for_user("alice", Path::new(r"C:\Users\alice\AppData\Roaming\ai.transfer.manager"));
        let (m_dev, p_dev) = scoped_names_for_user(
            "alice",
            Path::new(r"C:\Users\alice\AppData\Roaming\ai.transfer.manager-dev"),
        );
        let (m_other, p_other) =
            scoped_names_for_user("bob", Path::new(r"C:\Users\alice\AppData\Roaming\ai.transfer.manager"));
        assert_ne!(m_prod, m_dev);
        assert_ne!(p_prod, p_dev);
        assert_ne!(p_prod, p_other);
        assert_ne!(m_prod, m_other);
        assert!(m_prod.starts_with(r"Local\MossDL-"));
        assert!(p_prod.starts_with(r"\\.\pipe\MossDL-"));
    }

    #[cfg(windows)]
    #[test]
    fn pipe_roundtrip_forwards_arguments() {
        let dir = std::env::temp_dir().join(format!("mossdl-pipe-test-{}", std::process::id()));
        let (tx, rx) = std::sync::mpsc::channel();
        let tx = std::sync::Mutex::new(tx);
        serve(&dir, move |args| {
            let _ = tx.lock().unwrap().send(args);
        });
        let (_, pipe_name) = scoped_names(&dir);
        let payload = serde_json::to_string(&vec!["https://example.com/file.zip"]).unwrap();
        let start = std::time::Instant::now();
        while !send_pipe(&pipe_name, &payload) {
            assert!(start.elapsed().as_secs() < 3, "instance pipe never became ready");
            std::thread::sleep(std::time::Duration::from_millis(20));
        }
        let received = rx.recv_timeout(std::time::Duration::from_secs(3)).unwrap();
        assert_eq!(received, vec!["https://example.com/file.zip".to_string()]);
    }
}

//! Cross-platform OS file/folder/URL opener and host-process environment sanitizer.
//!
//! Inside a Linux AppImage, `AppRun` prepends `$APPDIR/usr/lib` to `LD_LIBRARY_PATH`
//! and sets GLib/GTK/Qt/Python module overrides. Host binaries (`xdg-open`, `gio`,
//! `nemo`, `dbus-send`, `python3`, etc.) dynamically link against those older
//! bundled libraries and crash with symbol lookup errors unless the child
//! environment is sanitized.
//!
//! All fire-and-forget opener children are also reaped on a detached thread so
//! MossDL never accumulates `<defunct>` zombie processes on Unix.

#[cfg(any(unix, test))]
use std::collections::HashSet;
use std::ffi::{OsStr, OsString};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};

/// Environment variables injected by AppImage / linuxdeploy / PyInstaller that
/// point at bundled runtime assets and break host system binaries.
#[cfg(any(unix, test))]
const STRIP_APPIMAGE_VARS: &[&str] = &[
    "GIO_EXTRA_MODULES",
    "GIO_MODULE_DIR",
    "GDK_PIXBUF_MODULE_FILE",
    "GDK_PIXBUF_MODULEDIR",
    "GTK_PATH",
    "GTK_IM_MODULE_FILE",
    "GTK_EXE_PREFIX",
    "GTK_DATA_PREFIX",
    "GSETTINGS_SCHEMA_DIR",
    "QT_PLUGIN_PATH",
    "QML2_IMPORT_PATH",
    "QT_QPA_PLATFORM_PLUGIN_PATH",
    "GST_PLUGIN_PATH",
    "GST_PLUGIN_SYSTEM_PATH",
    "GST_PLUGIN_SCANNER",
    "PYTHONHOME",
    "PYTHONPATH",
    "PERLLIB",
    "PERL5LIB",
    "APPIMAGE",
    "APPDIR",
    "ARGV0",
    "OWD",
];

/// Colon-separated path list variables where AppImage prepends `$APPDIR/...`
/// entries alongside valid host system paths.
#[cfg(any(unix, test))]
const FILTER_PATH_LIST_VARS: &[&str] = &[
    "LD_LIBRARY_PATH",
    "LD_PRELOAD",
    "PATH",
    "XDG_DATA_DIRS",
    "XDG_CONFIG_DIRS",
];

#[cfg(any(unix, test))]
#[derive(Debug, Default, PartialEq, Eq)]
pub(crate) struct EnvSanitizePlan {
    pub remove: Vec<String>,
    pub set: Vec<(String, String)>,
}

#[cfg(any(unix, test))]
fn path_is_within_prefix(entry: &str, prefix: &str) -> bool {
    let trimmed_entry = entry.trim().trim_end_matches('/');
    let trimmed_prefix = prefix.trim().trim_end_matches('/');
    if trimmed_entry.is_empty() || trimmed_prefix.is_empty() {
        return false;
    }
    trimmed_entry == trimmed_prefix
        || trimmed_entry
            .strip_prefix(trimmed_prefix)
            .map(|rest| rest.starts_with('/'))
            .unwrap_or(false)
}

#[cfg(any(unix, test))]
fn filter_colon_list(raw: &str, appdir: Option<&str>) -> Option<String> {
    let kept: Vec<&str> = raw
        .split(':')
        .map(str::trim)
        .filter(|entry| {
            if entry.is_empty() {
                return false;
            }
            if let Some(dir) = appdir {
                if path_is_within_prefix(entry, dir) {
                    return false;
                }
            }
            if entry.starts_with("/tmp/.mount_") {
                return false;
            }
            true
        })
        .collect();
    if kept.is_empty() {
        None
    } else {
        Some(kept.join(":"))
    }
}

/// Compute environment mutations required to sanitize a child process spawned
/// from an AppImage or PyInstaller-wrapped parent.
#[cfg(any(unix, test))]
pub(crate) fn compute_host_env_plan<'a, I>(vars: I) -> EnvSanitizePlan
where
    I: IntoIterator<Item = (&'a str, &'a str)>,
{
    let env_map: std::collections::HashMap<&'a str, &'a str> = vars.into_iter().collect();
    let appdir = env_map
        .get("APPDIR")
        .copied()
        .map(str::trim)
        .filter(|v| !v.is_empty());
    let in_appimage = appdir.is_some()
        || env_map
            .get("APPIMAGE")
            .copied()
            .map(|v| !v.trim().is_empty())
            .unwrap_or(false);

    let mut plan = EnvSanitizePlan::default();
    let mut handled: HashSet<&str> = HashSet::new();

    // Restore PyInstaller's saved LD_LIBRARY_PATH_ORIG if present, still filtering
    // out any AppDir entries that may have been captured before PyInstaller ran.
    if let Some(&orig_ld) = env_map.get("LD_LIBRARY_PATH_ORIG") {
        plan.remove.push("LD_LIBRARY_PATH_ORIG".to_string());
        handled.insert("LD_LIBRARY_PATH");
        if let Some(cleaned) = filter_colon_list(orig_ld, appdir) {
            plan.set.push(("LD_LIBRARY_PATH".to_string(), cleaned));
        } else {
            plan.remove.push("LD_LIBRARY_PATH".to_string());
        }
    }

    if !in_appimage {
        return plan;
    }

    for &var in FILTER_PATH_LIST_VARS {
        if handled.contains(var) {
            continue;
        }
        if let Some(&raw) = env_map.get(var) {
            match filter_colon_list(raw, appdir) {
                Some(cleaned) if cleaned != raw => {
                    plan.set.push((var.to_string(), cleaned));
                }
                None => {
                    plan.remove.push(var.to_string());
                }
                _ => {}
            }
        }
    }

    for &var in STRIP_APPIMAGE_VARS {
        if env_map.contains_key(var) {
            plan.remove.push(var.to_string());
        }
    }

    plan
}

/// Remove AppImage / bundled runtime overrides from `command` on Unix so host
/// binaries resolve against system libraries.
pub(crate) fn sanitize_host_env(command: &mut Command) {
    #[cfg(unix)]
    {
        let owned: Vec<(String, String)> = std::env::vars().collect();
        let borrowed: Vec<(&str, &str)> = owned
            .iter()
            .map(|(k, v)| (k.as_str(), v.as_str()))
            .collect();
        let plan = compute_host_env_plan(borrowed);
        for key in plan.remove {
            command.env_remove(key);
        }
        for (key, value) in plan.set {
            command.env(key, value);
        }
    }
    #[cfg(not(unix))]
    {
        let _ = command;
    }
}

/// Spawn `command` detached from inherited stdio and reap the child on a
/// background thread so Unix never accumulates zombie processes.
pub(crate) fn spawn_and_reap(mut command: Command, label: &str) -> Result<(), String> {
    command
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::piped());
    let child = command.spawn().map_err(|error| {
        eprintln!("[DesktopShell] Failed to spawn {}: {}", label, error);
        error.to_string()
    })?;
    reap_child_in_background(child, label.to_string());
    Ok(())
}

fn reap_child_in_background(child: Child, label: String) {
    let builder = std::thread::Builder::new().name("shell-open-reaper".to_string());
    let thread_label = label.clone();
    if let Err(err) = builder.spawn(move || match child.wait_with_output() {
        Ok(output) if !output.status.success() => {
            let stderr = String::from_utf8_lossy(&output.stderr);
            let detail = stderr.trim();
            if detail.is_empty() {
                eprintln!(
                    "[DesktopShell] {} exited with status {}",
                    thread_label, output.status
                );
            } else {
                eprintln!(
                    "[DesktopShell] {} exited with status {}: {}",
                    thread_label, output.status, detail
                );
            }
        }
        Ok(_) => {}
        Err(wait_err) => {
            eprintln!("[DesktopShell] Failed to reap {}: {}", thread_label, wait_err);
        }
    }) {
        eprintln!(
            "[DesktopShell] Failed to start reaper thread for {}: {}",
            label, err
        );
    }
}

/// Normalize a Windows path for `explorer.exe` / `rundll32.exe`:
/// convert forward slashes to backslashes and strip any `\\?\` verbatim prefix.
#[cfg(any(windows, test))]
pub(crate) fn normalize_windows_path(path: &Path) -> String {
    let raw = path.to_string_lossy().replace('/', "\\");
    if let Some(stripped) = raw.strip_prefix(r"\\?\UNC\") {
        format!(r"\\{}", stripped)
    } else if let Some(stripped) = raw.strip_prefix(r"\\?\") {
        stripped.to_string()
    } else {
        raw
    }
}

/// Percent-encode a local path as a `file://` URI suitable for
/// `org.freedesktop.FileManager1` (`ShowItems` / `ShowFolders`).
#[cfg(any(all(unix, not(target_os = "macos")), test))]
pub(crate) fn path_to_file_uri(path: &Path) -> String {
    let raw = path.to_string_lossy();
    let mut encoded = String::with_capacity(raw.len() + 16);
    encoded.push_str("file://");
    for byte in raw.as_bytes() {
        let ch = *byte;
        let is_unreserved = ch.is_ascii_alphanumeric()
            || matches!(ch, b'/' | b'-' | b'_' | b'.' | b'~' | b':');
        if is_unreserved {
            encoded.push(ch as char);
        } else {
            encoded.push_str(&format!("%{:02X}", ch));
        }
    }
    encoded
}

/// Try opening or revealing a path via `org.freedesktop.FileManager1` on Linux.
/// Returns `true` when D-Bus reported success; `false` triggers the `xdg-open` fallback.
#[cfg(all(unix, not(target_os = "macos")))]
fn try_freedesktop_file_manager(method: &str, path: &Path) -> bool {
    let abs = std::fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf());
    let uri = path_to_file_uri(&abs);
    let mut cmd = Command::new("dbus-send");
    sanitize_host_env(&mut cmd);
    cmd.args([
        "--session",
        "--print-reply",
        "--reply-timeout=1500",
        "--dest=org.freedesktop.FileManager1",
        "/org/freedesktop/FileManager1",
        &format!("org.freedesktop.FileManager1.{method}"),
        &format!("array:string:{uri}"),
        "string:",
    ])
    .stdin(Stdio::null())
    .stdout(Stdio::null())
    .stderr(Stdio::null());
    match cmd.status() {
        Ok(status) => status.success(),
        Err(_) => false,
    }
}

/// Open a URL (`http://` or `https://`) or a local file/directory in the OS default handler.
pub(crate) fn open_path_blocking(path: String) -> Result<(), String> {
    if path.starts_with("http://") || path.starts_with("https://") {
        // URLs come from remote pages, so they must never pass through a shell:
        // `cmd /C start` treats `&`, `|` and `^` in a URL as command syntax.
        #[cfg(target_os = "windows")]
        let command = {
            let mut command = Command::new("rundll32.exe");
            command.args(["url.dll,FileProtocolHandler", &path]);
            command
        };
        #[cfg(target_os = "macos")]
        let command = {
            let mut command = Command::new("open");
            command.arg(&path);
            command
        };
        #[cfg(all(unix, not(target_os = "macos")))]
        let command = {
            let mut command = Command::new("xdg-open");
            sanitize_host_env(&mut command);
            command.arg(&path);
            command
        };
        return spawn_and_reap(command, &format!("open URL '{path}'"));
    }

    let path_buf = PathBuf::from(&path);
    if !path_buf.exists() {
        return Err("path does not exist".into());
    }

    #[cfg(target_os = "windows")]
    let command = {
        let win_path = normalize_windows_path(&path_buf);
        let mut command = Command::new("explorer.exe");
        command.arg(&win_path);
        command
    };
    #[cfg(target_os = "macos")]
    let command = {
        let mut command = Command::new("open");
        command.arg(&path_buf);
        command
    };
    #[cfg(all(unix, not(target_os = "macos")))]
    let command = {
        if path_buf.is_dir() && try_freedesktop_file_manager("ShowFolders", &path_buf) {
            return Ok(());
        }
        let mut command = Command::new("xdg-open");
        sanitize_host_env(&mut command);
        command.arg(&path_buf);
        command
    };
    spawn_and_reap(command, &format!("open path '{}'", path_buf.display()))
}

/// Trigger the OS "Open with…" application picker for a downloaded file.
#[cfg_attr(windows, allow(dead_code))]
pub(crate) fn open_with_blocking(path: String) -> Result<(), String> {
    if path.starts_with("http://") || path.starts_with("https://") {
        return Err("cannot open a URL with Open With".into());
    }
    let path_buf = PathBuf::from(&path);
    if !path_buf.exists() {
        return Err("file does not exist on disk".into());
    }
    if !path_buf.is_file() {
        return Err("path is not a file".into());
    }

    #[cfg(target_os = "windows")]
    let command = {
        let win_path = normalize_windows_path(&path_buf);
        let mut command = Command::new("rundll32.exe");
        command.args(["shell32.dll,OpenAs_RunDLL", &win_path]);
        command
    };
    #[cfg(target_os = "macos")]
    let command = {
        let mut command = Command::new("open");
        command.arg(&path_buf);
        command
    };
    #[cfg(all(unix, not(target_os = "macos")))]
    let command = {
        let mut command = Command::new("xdg-open");
        sanitize_host_env(&mut command);
        command.arg(&path_buf);
        command
    };
    spawn_and_reap(command, &format!("open_with '{}'", path_buf.display()))
}

/// Open the containing folder in the OS file manager, highlighting the file when possible.
pub(crate) fn reveal_in_folder_blocking(path: String) -> Result<(), String> {
    let path_buf = PathBuf::from(&path);
    if !path_buf.exists() {
        return Err("path does not exist".into());
    }
    if path_buf.is_dir() {
        return open_path_blocking(path);
    }

    #[cfg(target_os = "windows")]
    let command = {
        use std::os::windows::process::CommandExt;
        let win_path = normalize_windows_path(&path_buf);
        if win_path.contains('"') {
            return Err("invalid path character".into());
        }
        let mut command = Command::new("explorer.exe");
        command.raw_arg(format!("/select,\"{}\"", win_path));
        command
    };
    #[cfg(target_os = "macos")]
    let command = {
        let mut command = Command::new("open");
        command.arg("-R").arg(&path_buf);
        command
    };
    #[cfg(all(unix, not(target_os = "macos")))]
    let command = {
        if try_freedesktop_file_manager("ShowItems", &path_buf) {
            return Ok(());
        }
        let target = path_buf.parent().unwrap_or(path_buf.as_path());
        let mut command = Command::new("xdg-open");
        sanitize_host_env(&mut command);
        command.arg(target);
        command
    };
    spawn_and_reap(
        command,
        &format!("reveal_in_folder '{}'", path_buf.display()),
    )
}

/// Resolve the persistent executable path for autostart registration.
/// Inside a Linux AppImage, `current_exe()` points to a temporary `/tmp/.mount_*`
/// FUSE mount; prefer `$APPIMAGE` when it points to an existing file.
pub(crate) fn resolve_autostart_executable(
    appimage_env: Option<&OsStr>,
    current_exe: Option<PathBuf>,
) -> Option<PathBuf> {
    if let Some(raw) = appimage_env {
        let candidate = PathBuf::from(raw);
        if !candidate.as_os_str().is_empty() && candidate.is_file() {
            return Some(candidate);
        }
    }
    current_exe
}

/// True when `path` resides inside a temporary AppImage FUSE mount (`$APPDIR` or `/tmp/.mount_`).
pub(crate) fn is_ephemeral_appimage_path(path: &Path, appdir_env: Option<&OsStr>) -> bool {
    let text = path.to_string_lossy();
    if text.starts_with("/tmp/.mount_") {
        return true;
    }
    if let Some(raw) = appdir_env {
        if !raw.is_empty() && path.starts_with(Path::new(raw)) {
            return true;
        }
    }
    false
}

/// Compute the persistent path where an AppImage native-host binary is staged
/// without touching the filesystem (used by read-only status checks).
pub(crate) fn expected_persistent_native_host_path(
    source: &Path,
    data_dir: &Path,
    appdir_env: Option<&OsStr>,
    appimage_env: Option<&OsStr>,
) -> PathBuf {
    let in_appimage = appimage_env.map(|v| !v.is_empty()).unwrap_or(false)
        || is_ephemeral_appimage_path(source, appdir_env);
    if !in_appimage {
        return source.to_path_buf();
    }
    let file_name = source
        .file_name()
        .map(OsString::from)
        .unwrap_or_else(|| OsString::from("mossdl-native-host"));
    data_dir.join("browser-registration").join(file_name)
}

/// Stage an ephemeral AppImage native-host binary into `<data_dir>/browser-registration/`
/// so Chrome/Firefox native messaging manifests survive AppImage restarts.
pub(crate) fn stage_persistent_native_host(
    source: &Path,
    data_dir: &Path,
    appdir_env: Option<&OsStr>,
    appimage_env: Option<&OsStr>,
) -> Result<PathBuf, String> {
    let dest = expected_persistent_native_host_path(source, data_dir, appdir_env, appimage_env);
    if dest == source {
        return Ok(dest);
    }
    if let Some(dest_dir) = dest.parent() {
        std::fs::create_dir_all(dest_dir)
            .map_err(|e| format!("create {}: {e}", dest_dir.display()))?;
    }

    let needs_copy = match (std::fs::read(source), std::fs::read(&dest)) {
        (Ok(src_bytes), Ok(dst_bytes)) => src_bytes != dst_bytes,
        (Ok(_), Err(_)) => true,
        (Err(e), _) => return Err(format!("read {}: {e}", source.display())),
    };
    if needs_copy {
        let tmp = dest.with_extension("tmp");
        std::fs::copy(source, &tmp)
            .map_err(|e| format!("copy native host to {}: {e}", tmp.display()))?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let _ = std::fs::set_permissions(&tmp, std::fs::Permissions::from_mode(0o755));
        }
        std::fs::rename(&tmp, &dest)
            .map_err(|e| format!("activate staged native host {}: {e}", dest.display()))?;
    }
    Ok(dest)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn appimage_env_plan_strips_appdir_and_keeps_host_paths() {
        let vars = vec![
            ("APPIMAGE", "/home/alice/MossDL.AppImage"),
            ("APPDIR", "/tmp/.mount_MossDL1234"),
            ("LD_LIBRARY_PATH", "/tmp/.mount_MossDL1234/usr/lib:/opt/custom/lib"),
            ("LD_PRELOAD", "/tmp/.mount_MossDL1234/usr/lib/libfoo.so"),
            ("PATH", "/tmp/.mount_MossDL1234/usr/bin:/usr/local/bin:/usr/bin"),
            ("XDG_DATA_DIRS", "/tmp/.mount_MossDL1234/usr/share:/usr/share"),
            ("GIO_EXTRA_MODULES", "/tmp/.mount_MossDL1234/usr/lib/gio/modules"),
            ("GDK_PIXBUF_MODULE_FILE", "/tmp/.mount_MossDL1234/usr/lib/gdk-pixbuf/loaders.cache"),
            ("GTK_PATH", "/tmp/.mount_MossDL1234/usr/lib/gtk-3.0"),
            ("PYTHONHOME", "/tmp/.mount_MossDL1234/usr"),
            ("HOME", "/home/alice"),
        ];
        let plan = compute_host_env_plan(vars);

        assert!(plan.set.contains(&("LD_LIBRARY_PATH".into(), "/opt/custom/lib".into())));
        assert!(plan.set.contains(&("PATH".into(), "/usr/local/bin:/usr/bin".into())));
        assert!(plan.set.contains(&("XDG_DATA_DIRS".into(), "/usr/share".into())));
        assert!(plan.remove.contains(&"LD_PRELOAD".to_string()));
        assert!(plan.remove.contains(&"GIO_EXTRA_MODULES".to_string()));
        assert!(plan.remove.contains(&"GDK_PIXBUF_MODULE_FILE".to_string()));
        assert!(plan.remove.contains(&"GTK_PATH".to_string()));
        assert!(plan.remove.contains(&"PYTHONHOME".to_string()));
        assert!(plan.remove.contains(&"APPIMAGE".to_string()));
        assert!(plan.remove.contains(&"APPDIR".to_string()));
        assert!(!plan.remove.contains(&"HOME".to_string()));
    }

    #[test]
    fn appimage_env_plan_removes_ld_library_path_when_only_appdir() {
        let vars = vec![
            ("APPDIR", "/tmp/.mount_MossDLxyz"),
            ("LD_LIBRARY_PATH", "/tmp/.mount_MossDLxyz/usr/lib:/tmp/.mount_MossDLxyz/usr/lib/x86_64-linux-gnu"),
        ];
        let plan = compute_host_env_plan(vars);
        assert!(plan.remove.contains(&"LD_LIBRARY_PATH".to_string()));
        assert!(!plan.set.iter().any(|(k, _)| k == "LD_LIBRARY_PATH"));
    }

    #[test]
    fn pyinstaller_ld_library_path_orig_restored_outside_appimage() {
        let vars = vec![
            ("LD_LIBRARY_PATH", "/tmp/_MEIabc123"),
            ("LD_LIBRARY_PATH_ORIG", "/usr/local/lib"),
        ];
        let plan = compute_host_env_plan(vars);
        assert!(plan.remove.contains(&"LD_LIBRARY_PATH_ORIG".to_string()));
        assert!(plan.set.contains(&("LD_LIBRARY_PATH".into(), "/usr/local/lib".into())));
    }

    #[test]
    fn pyinstaller_empty_orig_removes_ld_library_path() {
        let vars = vec![
            ("LD_LIBRARY_PATH", "/tmp/_MEIabc123"),
            ("LD_LIBRARY_PATH_ORIG", ""),
        ];
        let plan = compute_host_env_plan(vars);
        assert!(plan.remove.contains(&"LD_LIBRARY_PATH_ORIG".to_string()));
        assert!(plan.remove.contains(&"LD_LIBRARY_PATH".to_string()));
    }

    #[test]
    fn non_appimage_clean_env_is_noop() {
        let vars = vec![
            ("PATH", "/usr/bin:/bin"),
            ("LD_LIBRARY_PATH", "/opt/cuda/lib64"),
        ];
        let plan = compute_host_env_plan(vars);
        assert!(plan.remove.is_empty());
        assert!(plan.set.is_empty());
    }

    #[test]
    fn path_to_file_uri_encodes_spaces_and_special_chars() {
        let uri = path_to_file_uri(Path::new("/home/alice/My Downloads/foo #1 (100%).zip"));
        assert_eq!(uri, "file:///home/alice/My%20Downloads/foo%20%231%20%28100%25%29.zip");
    }

    #[test]
    fn normalize_windows_path_converts_slashes_and_strips_verbatim_prefix() {
        assert_eq!(
            normalize_windows_path(Path::new("C:/Users/alice/Downloads/file.zip")),
            r"C:\Users\alice\Downloads\file.zip"
        );
        assert_eq!(
            normalize_windows_path(Path::new(r"\\?\C:\Users\alice\Downloads")),
            r"C:\Users\alice\Downloads"
        );
        assert_eq!(
            normalize_windows_path(Path::new(r"\\?\UNC\server\share\file.zip")),
            r"\\server\share\file.zip"
        );
    }

    struct TempTestDir(PathBuf);

    impl TempTestDir {
        fn new(tag: &str) -> Self {
            static COUNTER: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
            let id = COUNTER.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
            let path = std::env::temp_dir().join(format!(
                "mossdl-shell-open-test-{}-{}-{}",
                std::process::id(),
                tag,
                id
            ));
            let _ = std::fs::remove_dir_all(&path);
            std::fs::create_dir_all(&path).unwrap();
            Self(path)
        }

        fn path(&self) -> &Path {
            &self.0
        }
    }

    impl Drop for TempTestDir {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn ephemeral_appimage_detection_and_staging() {
        let tmp = TempTestDir::new("stage");
        let fake_appdir = tmp.path().join("mount");
        let data_dir = tmp.path().join("data");
        std::fs::create_dir_all(&fake_appdir).unwrap();
        let src_bin = fake_appdir.join("mossdl-native-host");
        std::fs::write(&src_bin, b"binary-v1").unwrap();

        assert!(is_ephemeral_appimage_path(&src_bin, Some(fake_appdir.as_os_str())));
        assert!(is_ephemeral_appimage_path(
            Path::new("/tmp/.mount_MossDL1234/usr/bin/mossdl-native-host"),
            None
        ));
        assert!(!is_ephemeral_appimage_path(
            Path::new("/usr/lib/mossdl/mossdl-native-host"),
            None
        ));

        let staged = stage_persistent_native_host(
            &src_bin,
            &data_dir,
            Some(fake_appdir.as_os_str()),
            None,
        )
        .unwrap();
        assert_eq!(staged, data_dir.join("browser-registration").join("mossdl-native-host"));
        assert_eq!(std::fs::read(&staged).unwrap(), b"binary-v1");

        // Updating source updates staged copy.
        std::fs::write(&src_bin, b"binary-v2").unwrap();
        let staged2 = stage_persistent_native_host(
            &src_bin,
            &data_dir,
            Some(fake_appdir.as_os_str()),
            None,
        )
        .unwrap();
        assert_eq!(staged2, staged);
        assert_eq!(std::fs::read(&staged2).unwrap(), b"binary-v2");
    }

    #[test]
    fn autostart_prefers_existing_appimage_over_current_exe() {
        let tmp = TempTestDir::new("autostart");
        let appimage = tmp.path().join("MossDL.AppImage");
        std::fs::write(&appimage, b"elf").unwrap();
        let resolved = resolve_autostart_executable(
            Some(appimage.as_os_str()),
            Some(PathBuf::from("/tmp/.mount_MossDL123/usr/bin/MossDL")),
        );
        assert_eq!(resolved, Some(appimage));

        // Missing APPIMAGE falls back to current_exe.
        let fallback = resolve_autostart_executable(
            Some(OsStr::new("/nonexistent/MossDL.AppImage")),
            Some(PathBuf::from("/usr/bin/MossDL")),
        );
        assert_eq!(fallback, Some(PathBuf::from("/usr/bin/MossDL")));
    }
}

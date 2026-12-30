//! Starting with the user session: a Run key value on Windows and an XDG `.desktop` entry on Linux,
//! matching `engine/autostart.py`.

use super::store::RustTaskStore;
use serde_json::{json, Value};

const APP: &str = "TransferManager";
const CLIPBOARD: &str = "TransferManagerClipboardWatcher";
#[cfg(windows)]
const RUN_KEY: &str = r"Software\Microsoft\Windows\CurrentVersion\Run";

pub fn try_handle(store: &RustTaskStore, method: &str, params: &Value) -> Result<Option<Value>, String> {
    let enabled = params["enabled"] == true;
    Ok(Some(match method {
        "app_get_autostart" => get(APP)?,
        "app_set_autostart" => {
            let answer = set(APP, enabled, params["command"].as_str())?;
            store.set_setting("app_autostart_enabled", &answer["enabled"])?;
            answer
        }
        "clipboard_get_autostart" => {
            let mut answer = get(CLIPBOARD)?;
            answer["consent"] = json!(store.flag("clipboard_autostart_consent")?);
            answer
        }
        "clipboard_set_autostart" => {
            let consent = params["consent"] == true;
            let mut answer = set(CLIPBOARD, enabled && consent, params["command"].as_str())?;
            store.set_setting("clipboard_autostart_consent", &json!(consent))?;
            store.set_setting("clipboard_autostart_enabled", &answer["enabled"])?;
            answer["consent"] = json!(consent);
            answer
        }
        _ => return Ok(None),
    }))
}

/// Until 0.5.1 the switch could be on without a start-up entry on Linux. Writes the missing entry once: after
/// that `app_autostart_enabled` is true, and an entry the user removes or turns off stays that way.
#[cfg(target_os = "linux")]
pub fn write_missing_entry(store: &RustTaskStore, command: &str) -> Result<bool, String> {
    write_missing_entry_in(store, &xdg::autostart_dir()?, command)
}

#[cfg(any(target_os = "linux", test))]
fn write_missing_entry_in(store: &RustTaskStore, dir: &std::path::Path, command: &str) -> Result<bool, String> {
    let wanted = store.get_settings()?["general"]["startWithWindows"] == true;
    if !wanted || store.flag("app_autostart_enabled")? || dir.join(xdg::desktop_filename(APP)).exists() {
        return Ok(false);
    }
    let answer = xdg::set_in(dir, APP, true, Some(command))?;
    store.set_setting("app_autostart_enabled", &answer["enabled"])?;
    Ok(true)
}

#[cfg(not(any(windows, target_os = "linux")))]
fn get(_name: &str) -> Result<Value, String> {
    Ok(json!({ "enabled": false, "supported": false, "command": null }))
}

#[cfg(not(any(windows, target_os = "linux")))]
fn set(_name: &str, _enabled: bool, _command: Option<&str>) -> Result<Value, String> {
    Ok(json!({ "enabled": false, "supported": false, "reason": "unsupported_os" }))
}

#[cfg(target_os = "linux")]
fn get(name: &str) -> Result<Value, String> {
    let dir = xdg::autostart_dir()?;
    xdg::get_in(&dir, name)
}

#[cfg(target_os = "linux")]
fn set(name: &str, enabled: bool, command: Option<&str>) -> Result<Value, String> {
    let dir = xdg::autostart_dir()?;
    xdg::set_in(&dir, name, enabled, command)
}

#[cfg(any(target_os = "linux", test))]
mod xdg {
    use serde_json::{json, Value};
    use std::path::Path;
    #[cfg(target_os = "linux")]
    use std::path::PathBuf;

    #[cfg(target_os = "linux")]
    pub fn autostart_dir() -> Result<PathBuf, String> {
        if let Some(xdg) = std::env::var_os("XDG_CONFIG_HOME").filter(|v| !v.is_empty()) {
            return Ok(PathBuf::from(xdg).join("autostart"));
        }
        let home = std::env::var_os("HOME").filter(|v| !v.is_empty()).ok_or("HOME is not set")?;
        Ok(PathBuf::from(home).join(".config").join("autostart"))
    }

    pub fn desktop_filename(name: &str) -> String {
        let slug: String = name.chars().filter(|c| c.is_ascii_alphanumeric() || *c == '-' || *c == '_').collect();
        let slug = if slug.is_empty() { "mossdl".to_string() } else { slug.to_ascii_lowercase() };
        format!("{slug}.desktop")
    }

    fn display_name(name: &str) -> &'static str {
        if name == super::CLIPBOARD { "MossDL Clipboard Watcher" } else { "MossDL" }
    }

    pub fn get_in(dir: &Path, name: &str) -> Result<Value, String> {
        let path = dir.join(desktop_filename(name));
        let content = match std::fs::read_to_string(&path) {
            Ok(text) => text,
            Err(err) if err.kind() == std::io::ErrorKind::NotFound => {
                return Ok(json!({ "enabled": false, "supported": true, "command": null }));
            }
            Err(err) => return Err(format!("Could not read autostart entry {}: {err}", path.display())),
        };
        let mut command: Option<String> = None;
        let mut disabled = false;
        for line in content.lines() {
            let trimmed = line.trim();
            if let Some(val) = trimmed.strip_prefix("Exec=") {
                command = Some(val.trim().to_string());
            } else if trimmed.eq_ignore_ascii_case("Hidden=true")
                || trimmed.eq_ignore_ascii_case("X-GNOME-Autostart-enabled=false")
            {
                disabled = true;
            }
        }
        let enabled = !disabled && command.as_deref().is_some_and(|c| !c.is_empty());
        Ok(json!({ "enabled": enabled, "supported": true, "command": if enabled { command } else { None } }))
    }

    pub fn set_in(dir: &Path, name: &str, enabled: bool, command: Option<&str>) -> Result<Value, String> {
        let path = dir.join(desktop_filename(name));
        if enabled {
            let exec = match command.filter(|c| !c.trim().is_empty()) {
                Some(cmd) => cmd.trim().to_string(),
                None => format!("\"{}\"", std::env::current_exe().map_err(|e| e.to_string())?.display()),
            };
            std::fs::create_dir_all(dir)
                .map_err(|err| format!("Could not create autostart directory {}: {err}", dir.display()))?;
            let content = format!(
                "[Desktop Entry]\nType=Application\nVersion=1.0\nName={}\nExec={exec}\nTerminal=false\nX-GNOME-Autostart-enabled=true\n",
                display_name(name)
            );
            std::fs::write(&path, content)
                .map_err(|err| format!("Could not write autostart entry {}: {err}", path.display()))?;
        } else {
            match std::fs::remove_file(&path) {
                Ok(()) => {}
                Err(err) if err.kind() == std::io::ErrorKind::NotFound => {}
                Err(err) => return Err(format!("Could not remove autostart entry {}: {err}", path.display())),
            }
        }
        get_in(dir, name)
    }

    #[cfg(test)]
    mod tests {
        use super::super::RustTaskStore;
        use super::*;

        #[test]
        fn a_missing_entry_is_written_once_and_only_when_wanted() {
            let base = std::env::temp_dir().join(format!("mossdl-autostart-missing-{}", std::process::id()));
            let _ = std::fs::remove_dir_all(&base);
            std::fs::create_dir_all(&base).unwrap();
            let store = RustTaskStore::open_or_bootstrap(&base.join("downloads.sqlite3")).unwrap();
            let (dir, entry) = (base.join("autostart"), base.join("autostart").join("transfermanager.desktop"));
            let write = || super::super::write_missing_entry_in(&store, &dir, "\"/opt/mossdl\"").unwrap();

            assert!(!write(), "the switch is off");
            store.update_settings(&json!({ "general": { "startWithWindows": true } })).unwrap();
            assert!(write());
            assert!(std::fs::read_to_string(&entry).unwrap().contains("Exec=\"/opt/mossdl\""));
            std::fs::remove_file(&entry).unwrap();
            assert!(!write(), "the user removed it");

            store.set_setting("app_autostart_enabled", &json!(false)).unwrap();
            std::fs::write(&entry, "[Desktop Entry]\nExec=x\nHidden=true\n").unwrap();
            assert!(!write(), "the user turned it off in the system's own list");
            drop(store);
            let _ = std::fs::remove_dir_all(&base);
        }

        #[test]
        fn xdg_desktop_entry_is_written_read_and_removed() {
            let dir = std::env::temp_dir().join(format!("mossdl-autostart-test-{}", std::process::id()));
            let _ = std::fs::remove_dir_all(&dir);

            let empty = get_in(&dir, super::super::APP).unwrap();
            assert_eq!(empty["enabled"], false);
            assert_eq!(empty["supported"], true);

            let written = set_in(&dir, super::super::APP, true, Some("\"/opt/mossdl/mossdl\"")).unwrap();
            assert_eq!(written["enabled"], true);
            assert_eq!(written["supported"], true);
            assert_eq!(written["command"], "\"/opt/mossdl/mossdl\"");

            let desktop = std::fs::read_to_string(dir.join("transfermanager.desktop")).unwrap();
            assert!(desktop.contains("[Desktop Entry]"));
            assert!(desktop.contains("Exec=\"/opt/mossdl/mossdl\""));
            assert!(desktop.contains("X-GNOME-Autostart-enabled=true"));

            let removed = set_in(&dir, super::super::APP, false, None).unwrap();
            assert_eq!(removed["enabled"], false);
            assert_eq!(removed["supported"], true);
            assert!(!dir.join("transfermanager.desktop").exists());

            let _ = std::fs::remove_dir_all(&dir);
        }
    }
}

#[cfg(windows)]
fn get(name: &str) -> Result<Value, String> {
    let command = registry::read(RUN_KEY, name)?;
    Ok(json!({ "enabled": command.as_deref().is_some_and(|c| !c.is_empty()), "supported": true, "command": command }))
}

#[cfg(windows)]
fn set(name: &str, enabled: bool, command: Option<&str>) -> Result<Value, String> {
    if enabled {
        let command = match command.filter(|c| !c.trim().is_empty()) {
            Some(command) => command.to_string(),
            // The shells name the program to start; without that it is the one running.
            None => format!("\"{}\"", std::env::current_exe().map_err(|e| e.to_string())?.display()),
        };
        registry::write(RUN_KEY, name, &command)?;
    } else {
        registry::remove(RUN_KEY, name)?;
    }
    get(name)
}

#[cfg(windows)]
mod registry {
    use windows_sys::Win32::Foundation::{ERROR_FILE_NOT_FOUND, ERROR_SUCCESS};
    use windows_sys::Win32::System::Registry::{
        RegDeleteKeyValueW, RegGetValueW, RegSetKeyValueW, HKEY_CURRENT_USER, REG_SZ, RRF_RT_REG_SZ,
    };

    fn wide(text: &str) -> Vec<u16> {
        text.encode_utf16().chain([0]).collect()
    }

    fn checked(code: u32, what: &str) -> Result<(), String> {
        if code == ERROR_SUCCESS { Ok(()) } else { Err(format!("Windows could not {what} the startup entry (error {code})")) }
    }

    pub fn read(key: &str, name: &str) -> Result<Option<String>, String> {
        let (key, name) = (wide(key), wide(name));
        let mut buffer = vec![0u16; 4096];
        let mut bytes = (buffer.len() * 2) as u32;
        // SAFETY: the strings end in NUL, and `bytes` is the size of `buffer`.
        let code = unsafe {
            RegGetValueW(HKEY_CURRENT_USER, key.as_ptr(), name.as_ptr(), RRF_RT_REG_SZ, std::ptr::null_mut(),
                buffer.as_mut_ptr().cast(), &mut bytes)
        };
        if code == ERROR_FILE_NOT_FOUND {
            return Ok(None);
        }
        checked(code, "read")?;
        buffer.truncate(bytes as usize / 2);
        Ok(Some(String::from_utf16_lossy(&buffer).trim_end_matches('\0').to_string()))
    }

    pub fn write(key: &str, name: &str, value: &str) -> Result<(), String> {
        let (key, name, value) = (wide(key), wide(name), wide(value));
        // SAFETY: the strings end in NUL, and the size covers `value` with its NUL.
        checked(unsafe {
            RegSetKeyValueW(HKEY_CURRENT_USER, key.as_ptr(), name.as_ptr(), REG_SZ, value.as_ptr().cast(), (value.len() * 2) as u32)
        }, "save")
    }

    pub fn remove(key: &str, name: &str) -> Result<(), String> {
        let (key, name) = (wide(key), wide(name));
        // SAFETY: the strings end in NUL.
        match unsafe { RegDeleteKeyValueW(HKEY_CURRENT_USER, key.as_ptr(), name.as_ptr()) } {
            ERROR_FILE_NOT_FOUND => Ok(()),
            code => checked(code, "remove"),
        }
    }

    #[cfg(test)]
    mod tests {
        /// A key of its own: the real Run key would change what starts on this computer.
        #[test]
        fn a_value_is_written_read_and_removed() {
            use windows_sys::Win32::System::Registry::{RegDeleteTreeW, HKEY_CURRENT_USER};
            let key = format!(r"Software\MossDL-test-{}", std::process::id());
            assert_eq!(super::read(&key, "x").unwrap(), None);
            super::remove(&key, "x").unwrap();
            super::write(&key, "x", "\"C:\\Prögram\\a.exe\"").unwrap();
            assert_eq!(super::read(&key, "x").unwrap().as_deref(), Some("\"C:\\Prögram\\a.exe\""));
            super::remove(&key, "x").unwrap();
            assert_eq!(super::read(&key, "x").unwrap(), None);
            let wide = super::wide(&key);
            assert_eq!(unsafe { RegDeleteTreeW(HKEY_CURRENT_USER, wide.as_ptr()) }, 0);
        }
    }
}
